"""家族 5：结果归属与卡片挂载属性测试（INV-5.1 ~ INV-5.3）。

覆盖：
1. [已免疫护栏] 后台车道、不可信回合、非本人回合挂载 inline_card 100% 拦截；同 card.id 幂等覆盖且上限 MAX_INLINE_CARDS=6；
2. [攻击 6e999d97 - Wave 2 靶标] 多会话并发下 hakoniwa_chat_interact 必须精确挂载到发起方 run_id：
   - 现网 chat_interact.py:784 无视 _MCP_TURN_META 直接读全局单例 nijika_bridge_state.busy_run_id，
     导致带正确 _meta 时与 busy_run_id 冲突自爆 403，丢 _meta 时把卡片/密码框静默串台挂进另一会话！
3. [攻击 6e999d97 - Wave 2 靶标] 多会话/双车道并发调用同名同参 MCP 工具且底层事件循环乱序消费时，
   exit_gate._PENDING_MCP_METAS 参数哈希 FIFO 队列将身份张冠李戴！
"""

from __future__ import annotations

import importlib.util
import json
from types import SimpleNamespace
from typing import Any

import pytest
from hypothesis import given, settings, strategies as st

from tests.runtime_invariants._pg_runtime import WT_ROOT, PgRuntime
from hakoniwa import chat_interact, nijika_bridge
from hakoniwa.auth import Principal, SCOPES


def _load_fresh_exit_gate() -> Any:
    path = WT_ROOT / "deploy" / "runtime" / "exit_gate" / "__init__.py"
    spec = importlib.util.spec_from_file_location("exit_gate_inv_f5", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


async def _make_running_owner_turn(rt: PgRuntime, thread_id: int, trusted: bool = True) -> tuple[int, int]:
    async with rt.pool.acquire() as c, c.transaction():
        rid = await c.fetchval(
            "INSERT INTO butler_runs(job, trigger, model, status, request_context) VALUES ('ask', 'owner', 'hermes-nijika', 'running', $1) RETURNING id",
            rt.sealer.seal("{}"),
        )
        qid = await nijika_bridge.enqueue_task(
            c, rt.sealer, task_kind="user_chat", prompt=f"turn-t{thread_id}", sender="owner",
            run_id=rid, context={"chat_thread_id": thread_id, "wake": {"trusted_input": trusted}},
        )
        return int(rid), int(qid)


@pytest.mark.locked_regression
@settings(max_examples=20, deadline=None)
@given(card_ids=st.lists(st.sampled_from(["c1", "c2", "c3", "c4", "c5", "c6", "c7", "c8"]), min_size=1, max_size=12))
def test_inline_card_guards_idempotency_and_cap(pg_runtime: PgRuntime, card_ids: list[str]) -> None:
    """INV-5.3：后台车道与不可信回合必拒；同 card_id 幂等去重覆盖且保留最近 MAX_INLINE_CARDS=6 张。"""
    pg_runtime.reset()

    async def _run() -> None:
        rid_ok, qid_ok = await _make_running_owner_turn(pg_runtime, 1, trusted=True)
        rid_untr, qid_untr = await _make_running_owner_turn(pg_runtime, 2, trusted=False)

        async with pg_runtime.pool.acquire() as c:
            # 1. 后台车道必拒
            tok_bg = nijika_bridge.set_mcp_turn_meta({"run_id": rid_ok, "task_id": qid_ok, "lane": "bg"})
            try:
                with pytest.raises(PermissionError, match="后台车道禁止"):
                    await nijika_bridge.push_inline_card(c, pg_runtime.sealer, None, rid_ok, {"id": "x", "kind": "widget"})
            finally:
                nijika_bridge.reset_mcp_turn_meta(tok_bg)

            # 2. 不可信回合必拒
            tok_un = nijika_bridge.set_mcp_turn_meta({"run_id": rid_untr, "task_id": qid_untr, "lane": "chat"})
            try:
                with pytest.raises(PermissionError, match="不可信唤醒"):
                    await nijika_bridge.push_inline_card(c, pg_runtime.sealer, None, rid_untr, {"id": "x", "kind": "widget"})
            finally:
                nijika_bridge.reset_mcp_turn_meta(tok_un)

            # 3. 合法本人回合按序压入 card_ids：同 id 幂等覆盖，最多留 6 张
            tok_ok = nijika_bridge.set_mcp_turn_meta({"run_id": rid_ok, "task_id": qid_ok, "lane": "chat"})
            try:
                for idx, cid in enumerate(card_ids):
                    await nijika_bridge.push_inline_card(
                        c, pg_runtime.sealer, None, rid_ok, {"id": cid, "kind": "widget", "seq": idx},
                    )
            finally:
                nijika_bridge.reset_mcp_turn_meta(tok_ok)

            raw_rc = await c.fetchval("SELECT request_context FROM butler_runs WHERE id=$1", rid_ok)
            stored = json.loads(pg_runtime.sealer.open(raw_rc))["inline_cards"]
            got_ids = [x["id"] for x in stored]
            assert len(got_ids) == len(set(got_ids)) <= nijika_bridge.MAX_INLINE_CARDS
            # 参考语义：按序去重保留最后一次出现的位置，截断末尾 6 个
            expected_order: list[str] = []
            for cid in card_ids:
                if cid in expected_order:
                    expected_order.remove(cid)
                expected_order.append(cid)
            assert got_ids == expected_order[-nijika_bridge.MAX_INLINE_CARDS :]

    pg_runtime.run(_run())


@pytest.mark.wave2_target
def test_BREACH_concurrent_chat_interact_hits_403_or_cross_mounts_via_busy_run_id(pg_runtime: PgRuntime) -> None:
    """INV-5.1 [攻击 6e999d97 - Wave 2]：两个会话（线程 1 与线程 2）并发处于 running 时：
    后认领的线程 2 覆盖了单例 nijika_bridge_state.busy_run_id = run_2；
    此时线程 1（已带精确 _MCP_TURN_META={run_id: run_1}）调用 execute_chat_interact 发选择卡，
    绝对应当成功挂入 run_1 且 run_2 零污染！现网因 chat_interact.py:784 硬读 busy_run_fn 直接自爆 403 或串台！"""
    pg_runtime.reset()

    async def _attack() -> None:
        run_1, qid_1 = await _make_running_owner_turn(pg_runtime, 501, trusted=True)
        run_2, qid_2 = await _make_running_owner_turn(pg_runtime, 502, trusted=True)

        # 两个不同会话依次被认领并发运行：nijika_bridge_state.busy_run_id 被后认领的 run_2 覆盖
        c1 = await nijika_bridge.poll_and_claim(pg_runtime.pool, pg_runtime.sealer, host="wsl", wait_sec=0.0, lane="chat")
        c2 = await nijika_bridge.poll_and_claim(pg_runtime.pool, pg_runtime.sealer, host="wsl", wait_sec=0.0, lane="chat")
        assert c1["task"]["run_id"] == run_1 and c2["task"]["run_id"] == run_2

        who = Principal("key", "nijika", frozenset(SCOPES))
        fake_state = SimpleNamespace(pool=pg_runtime.pool, sealer=pg_runtime.sealer, brain=None)

        tok = nijika_bridge.set_mcp_turn_meta({"run_id": run_1, "task_id": qid_1, "lane": "chat"})
        try:
            res = await chat_interact.nijika_interact_op(
                fake_state, who, op="choice",
                push_card_fn=nijika_bridge.push_inline_card,
                busy_run_fn=nijika_bridge.get_busy_run_id,
                prompt="请选择导出格式",
                options=["Markdown", "PDF"],
            )
        finally:
            nijika_bridge.reset_mcp_turn_meta(tok)

        assert res["ok"] is True and res["run_id"] == run_1
        async with pg_runtime.pool.acquire() as c:
            rc1 = json.loads(pg_runtime.sealer.open(await c.fetchval("SELECT request_context FROM butler_runs WHERE id=$1", run_1)))
            rc2 = json.loads(pg_runtime.sealer.open(await c.fetchval("SELECT request_context FROM butler_runs WHERE id=$1", run_2)))
        assert len(rc1.get("inline_cards") or []) == 1, f"卡片未挂到发起会话 run_1: {rc1}"
        assert len(rc2.get("inline_cards") or []) == 0, f"卡片串台污染了并发会话 run_2: {rc2}"

    pg_runtime.run(_attack())


@pytest.mark.wave2_target
@settings(max_examples=15, deadline=None)
@given(sections_arg=st.sampled_from(["waiting", "life", "projects"]))
def test_BREACH_same_args_concurrent_mcp_meta_fifo_inversion_swaps_identity(sections_arg: str) -> None:
    """INV-5.2 [攻击 6e999d97 / 验证 Wave 2 L5]：
    - 若旧版参数哈希表 pop_pending_mcp_meta 仍存在：复现同参并发协程乱序执行时会话 B 错拿会话 A 身份的反例；
    - Wave 2 L5 整块删除 _PENDING_MCP_METAS / pop_pending_mcp_meta 后：断言盲猜表已彻底清除，
      并经真实跨线程 copy_context() + 后台事件循环乱序 create_task(..., context=ctx) 验证 B=2002、A=1001 100% 精确归属！"""
    import asyncio
    import contextvars
    from concurrent.futures import ThreadPoolExecutor

    eg = _load_fresh_exit_gate()
    args = {"sections": sections_arg}

    if hasattr(eg, "pop_pending_mcp_meta"):
        with eg.wake_guard_context({"trusted_input": True}, task_id=11, run_id=1001, lane="chat", session_id="s-a", turn_task_id="t-a"):
            with eg.wake_guard_context({"trusted_input": True}, task_id=22, run_id=2002, lane="chat", session_id="s-b", turn_task_id="t-b"):
                assert eg.check_tool_call("mcp__alife__hakoniwa_nijika_context", args, task_id="t-a", session_id="s-a") is None
                assert eg.check_tool_call("mcp__alife__hakoniwa_nijika_context", args, task_id="t-b", session_id="s-b") is None
                popped_for_b = eg.pop_pending_mcp_meta("hakoniwa_nijika_context", args)
                assert popped_for_b is not None and popped_for_b["run_id"] == 2002, (
                    f"现网反例：残留 _PENDING_MCP_METAS 参数哈希 FIFO 队列导致协程重排时身份错配！协程 B 拿到了 {popped_for_b}"
                )
        return

    # Wave 2 L5 删墙后路径：_PENDING_MCP_METAS 已连根拔除，测试 copy_context() 跨线程 + 协程倒序执行零错配
    assert not hasattr(eg, "_PENDING_MCP_METAS"), "删除 pop_pending_mcp_meta 时须一并净删 _PENDING_MCP_METAS"
    blocks_path = WT_ROOT / "deploy" / "runtime" / "nijika_turn_blocks.py"
    spec = importlib.util.spec_from_file_location("turn_blocks_inv_f5", blocks_path)
    assert spec and spec.loader
    blocks = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(blocks)

    async def _verify_cross_loop_inversion() -> None:
        loop = asyncio.get_running_loop()
        gate_b_first = asyncio.Event()

        async def _mcp_call(who_tag: str) -> tuple[str, dict[str, Any] | None]:
            if who_tag == "A":
                await gate_b_first.wait()
            meta = blocks._MCP_TURN_CVAR.get() or eg.current_turn_meta()  # noqa: SLF001
            if who_tag == "B":
                gate_b_first.set()
            return who_tag, meta

        def _sync_worker(tag: str, tid: int, rid: int) -> tuple[str, dict[str, Any] | None]:
            from concurrent.futures import Future as ThreadFuture
            with blocks.enter_wake_guards({"trusted_input": True}, bridge_task_id=tid, bridge_run_id=rid, lane="chat", session_id=f"s-{tag}", turn_task_id=f"t-{tag}"):
                assert eg.check_tool_call("mcp__alife__hakoniwa_nijika_context", args, task_id=f"t-{tag}", session_id=f"s-{tag}") is None
                ctx = contextvars.copy_context()
                fut: ThreadFuture[tuple[str, dict[str, Any] | None]] = ThreadFuture()
                loop.call_soon_threadsafe(
                    lambda: loop.create_task(_mcp_call(tag), context=ctx).add_done_callback(
                        lambda t: fut.set_exception(exc) if (exc := t.exception()) else fut.set_result(t.result())
                    )
                )
                return fut.result(timeout=5.0)

        (_, meta_a), (_, meta_b) = await asyncio.gather(
            asyncio.to_thread(_sync_worker, "A", 11, 1001),
            asyncio.to_thread(_sync_worker, "B", 22, 2002),
        )
        assert meta_b is not None and meta_b.get("run_id") == 2002
        assert meta_a is not None and meta_a.get("run_id") == 1001

    asyncio.run(_verify_cross_loop_inversion())


@pytest.mark.wave2_target
def test_wave2_dual_lane_metaless_push_inline_card_fails_closed(pg_runtime: PgRuntime) -> None:
    """INV-5.1 [攻击 Wave 2 双车道缺 _meta 串挂]：
    当 1 条本人 user_chat 与 1 条后台任务同时处于 claimed 时：
    - 带精确 _meta(run_id=r_chat) 的主聊调用可正常挂载内联卡；
    - 缺失 _meta（无 run_id 且无 lane）的 key:nijika 调用必须 fail-closed 抛 403，严禁忽略并发后台任务而暗中把卡挂进本人主聊！"""
    from types import SimpleNamespace
    from hakoniwa import chat_interact, nijika_bridge
    from hakoniwa.auth import Principal, SCOPES

    pg_runtime.reset()

    async def _attack() -> None:
        async with pg_runtime.pool.acquire() as c, c.transaction():
            await c.execute("INSERT INTO chat_threads(id, title) VALUES (610, '') ON CONFLICT (id) DO NOTHING")
            r_chat = await c.fetchval(
                "INSERT INTO butler_runs(job, trigger, model, input, request_context, status) VALUES ('ask', 'owner', 'hermes-nijika', '', $1, 'running') RETURNING id",
                pg_runtime.sealer.seal('{"chat_thread_id": 610, "wake": {"trusted_input": true}}'),
            )
            t_chat = await nijika_bridge.enqueue_task(
                c, pg_runtime.sealer, task_kind="user_chat", prompt="主聊在线",
                sender="owner", run_id=r_chat, job="ask", context={"chat_thread_id": 610, "wake": {"trusted_input": True}},
            )
            await nijika_bridge.enqueue_task(
                c, pg_runtime.sealer, task_kind="agent_note", prompt="后台并发邮件",
                sender="key:mail_hook", job="mail_inbound", context={"wake": {"source": "inbound", "trusted_input": False}},
            )

        await nijika_bridge.poll_and_claim(pg_runtime.pool, pg_runtime.sealer, host="wsl", wait_sec=0.0, lane="chat", worker_boot_id="b-card")
        await nijika_bridge.poll_and_claim(pg_runtime.pool, pg_runtime.sealer, host="wsl", wait_sec=0.0, lane="bg", worker_boot_id="b-card")

        who = Principal("key", "nijika", frozenset(SCOPES))
        st_obj = SimpleNamespace(pool=pg_runtime.pool, sealer=pg_runtime.sealer, brain=None)

        tok = nijika_bridge.set_mcp_turn_meta({"run_id": int(r_chat), "task_id": int(t_chat), "lane": "chat"})
        try:
            ok_out = await chat_interact.nijika_interact_op(
                st_obj, who, op="choice", push_card_fn=nijika_bridge.push_inline_card,
                busy_run_fn=nijika_bridge.get_busy_run_id, prompt="带meta正常挂卡", options=["A", "B"],
            )
            assert ok_out["ok"] is True and ok_out["run_id"] == int(r_chat)
        finally:
            nijika_bridge.reset_mcp_turn_meta(tok)

        with pytest.raises(PermissionError, match="403"):
            await chat_interact.nijika_interact_op(
                st_obj, who, op="choice", push_card_fn=nijika_bridge.push_inline_card,
                busy_run_fn=nijika_bridge.get_busy_run_id, prompt="双车道缺meta盲挂", options=["X", "Y"],
            )

    pg_runtime.run(_attack())

