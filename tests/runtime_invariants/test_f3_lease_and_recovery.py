"""家族 3：跨机重启与租约恢复属性测试（INV-3.1 ~ INV-3.4）。

覆盖：
1. [已免疫护栏] 排队时间不侵占执行超时，纯心跳不冒充真实进展，持续进展长任务跨窗口零误杀；
2. [攻击 6e999d97 - Wave 1 靶标] Worker A 崩溃后，新实例 Worker B 经 /hello(boot_id) 握手应毫秒级解锁同线程 FIFO；
3. [攻击 6e999d97 - Wave 1 靶标] 旧僵尸 boot_id 晚归发 /progress 或 /complete 必须返回 HTTP 409 硬拒绝；
4. [攻击 6e999d97 - Wave 1 靶标] 已产生副作用（tools_started > 0）的后台任务在 Worker 崩溃失联后，
   严禁退回 pending 重跑，亦不得永久僵死在 claimed，必须转入 error 并落盘 receipt.state == 'unknown'。
"""

from __future__ import annotations

import asyncio

import pytest
from hypothesis import given, settings, strategies as st

from tests.runtime_invariants._pg_runtime import PgRuntime, STATE_MACHINE_SETTINGS
from hakoniwa import bg_control, nijika_bridge, server
from hakoniwa.auth import create_key
from tests.test_plain_chat import Gateway, running


@pytest.mark.locked_regression
def test_heartbeat_vs_real_progress_and_reaper_safety(rt_clean: PgRuntime) -> None:
    """INV-1.4 & INV-3.3：排队耗时不计入执行预算，纯心跳不伪装进展，真实活跃长任务跨窗口零误杀。"""
    async def _run() -> None:
        async with rt_clean.pool.acquire() as c:
            rid = await c.fetchval("INSERT INTO butler_runs(job, trigger, model, status) VALUES ('ask', 'owner', 'hermes-nijika', 'running') RETURNING id")
            tid = await nijika_bridge.enqueue_task(c, rt_clean.sealer, task_kind="user_chat", prompt="长任务分析", run_id=rid)
            await c.execute(
                "UPDATE nijika_inbox SET bridge_status='claimed', created_at=now()-interval '10 minutes', claimed_at=now()-interval '20 minutes', updated_at=now()-interval '3 minutes' WHERE id=$1",
                tid,
            )
        # 1. 纯心跳（无工具、无文本增量）不得刷新 updated_at
        await nijika_bridge.apply_progress(rt_clean.pool, None, {"task_id": tid, "run_id": rid, "phase": "thinking", "text_delta": ""})
        async with rt_clean.pool.acquire() as c:
            assert await c.fetchval("SELECT now() - updated_at > interval '2 minutes' FROM nijika_inbox WHERE id=$1", tid)

        # 2. 真实工具调用刷新活跃水位/续租，即使已运行 20 分钟，Reaper / watch_task 绝不误杀活跃长任务
        await nijika_bridge.apply_progress(rt_clean.pool, None, {"task_id": tid, "run_id": rid, "tool_start": {"tool": "hakoniwa_list"}})
        reaper = getattr(nijika_bridge, "reap_expired_inbox_leases", None)
        if callable(reaper):
            await reaper(rt_clean.pool, rt_clean.sealer)
            async with rt_clean.pool.acquire() as c:
                assert await c.fetchval("SELECT bridge_status FROM nijika_inbox WHERE id=$1", tid) == "claimed"
        elif hasattr(nijika_bridge, "watch_task"):
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(nijika_bridge.watch_task(rt_clean.pool, tid, poll=0.04), timeout=0.2)
        else:
            async with rt_clean.pool.acquire() as c:
                assert await c.fetchval("SELECT bridge_status FROM nijika_inbox WHERE id=$1", tid) == "claimed"

    rt_clean.run(_run())


@pytest.mark.wave1_target
def test_BREACH_crashed_worker_blocks_same_thread_fifo_without_boot_lease(
    rt_clean: PgRuntime, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """INV-3.1 [攻击 6e999d97]：Worker A 领走无副作用 user_chat 后进程崩溃，Worker B 带新 worker_boot_id
    调用 /api/nijika/bridge/hello 后应立即释放旧 claimed 行，使同线程消息立即可被认领，而非死锁 600s！"""
    async def _attack() -> None:
        async with running(rt_clean.settings, monkeypatch, Gateway()) as ac:
            async with server.state.pool.acquire() as c:
                bkey = await create_key(c, "bridge-f3-1", ["read", "write", "sealed", "nijika"])
                r1 = await c.fetchval("INSERT INTO butler_runs(job, trigger, model, status) VALUES ('ask', 'owner', 'hermes-nijika', 'running') RETURNING id")
                r2 = await c.fetchval("INSERT INTO butler_runs(job, trigger, model, status) VALUES ('ask', 'owner', 'hermes-nijika', 'running') RETURNING id")
                t1 = await nijika_bridge.enqueue_task(c, server.state.sealer, task_kind="user_chat", prompt="第一句", run_id=r1, context={"chat_thread_id": 301})
                t2 = await nijika_bridge.enqueue_task(c, server.state.sealer, task_kind="user_chat", prompt="第二句", run_id=r2, context={"chat_thread_id": 301})
            hdr = {"Authorization": f"Bearer {bkey}"}

            await ac.post("/api/nijika/bridge/hello", headers=hdr, json={"worker_boot_id": "boot-a", "host": "wsl"})
            p1 = await ac.post("/api/nijika/bridge/poll", headers=hdr, json={"worker_boot_id": "boot-a", "host": "wsl", "lane": "chat", "wait_sec": 0})
            assert p1.status_code == 200 and p1.json()["task"]["task_id"] == t1

            hello_b = await ac.post("/api/nijika/bridge/hello", headers=hdr, json={"worker_boot_id": "boot-b", "host": "wsl"})
            assert hello_b.status_code == 200, f"现网缺失 /api/nijika/bridge/hello 租约握手接口 (status={hello_b.status_code})"

            p2 = await ac.post("/api/nijika/bridge/poll", headers=hdr, json={"worker_boot_id": "boot-b", "host": "wsl", "lane": "chat", "wait_sec": 0})
            claimed_after_reboot = p2.json().get("task")
            assert claimed_after_reboot is not None and claimed_after_reboot["task_id"] in (t1, t2), (
                f"现网反例：Worker A 崩溃后同线程任务 #{t1}/#{t2} 仍被旧 claimed 行死锁阻塞！"
            )

    rt_clean.run(_attack())


@pytest.mark.wave1_target
def test_BREACH_zombie_worker_overwrites_task_without_boot_fencing(
    rt_clean: PgRuntime, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """INV-3.2 [攻击 6e999d97]：旧僵尸 worker_boot_id 在新实例接管后晚归发 /progress 或 /complete，必须返回 409 拒绝！"""
    async def _attack() -> None:
        async with running(rt_clean.settings, monkeypatch, Gateway()) as ac:
            async with server.state.pool.acquire() as c:
                bkey = await create_key(c, "bridge-f3-2", ["read", "write", "sealed", "nijika"])
                rid = await c.fetchval("INSERT INTO butler_runs(job, trigger, model, status) VALUES ('ask', 'owner', 'hermes-nijika', 'running') RETURNING id")
                tid = await nijika_bridge.enqueue_task(c, server.state.sealer, task_kind="user_chat", prompt="防脑裂测试", run_id=rid, context={"chat_thread_id": 401})
            hdr = {"Authorization": f"Bearer {bkey}"}

            await ac.post("/api/nijika/bridge/hello", headers=hdr, json={"worker_boot_id": "boot-old", "host": "wsl"})
            await ac.post("/api/nijika/bridge/poll", headers=hdr, json={"worker_boot_id": "boot-old", "host": "wsl", "lane": "chat", "wait_sec": 0})

            await ac.post("/api/nijika/bridge/hello", headers=hdr, json={"worker_boot_id": "boot-new", "host": "wsl"})
            await ac.post("/api/nijika/bridge/poll", headers=hdr, json={"worker_boot_id": "boot-new", "host": "wsl", "lane": "chat", "wait_sec": 0})

            late = await ac.post(
                "/api/nijika/bridge/complete",
                headers=hdr,
                json={"task_id": tid, "run_id": rid, "worker_boot_id": "boot-old", "status": "done", "reply": "僵尸脏数据"},
            )
            assert late.status_code == 409, (
                f"现网反例：旧僵尸 boot-old 晚归调用 /complete 未被 409 拦截，反而返回 {late.status_code} 覆写成功！"
            )

    rt_clean.run(_attack())


@pytest.mark.wave1_target
def test_BREACH_crashed_side_effect_bg_task_stuck_claimed_without_unknown_receipt(
    rt_clean: PgRuntime, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """INV-3.4 [攻击 6e999d97]：后台任务一旦 tools_started > 0 后遭遇 Worker 崩溃或租约过期：
    1) 绝不可退回 pending 重复执行；
    2) 不得永久僵死在 claimed，必须被 /hello 或 Reaper 回收为 error 并生成 bg_control receipt.state == 'unknown'！"""
    async def _attack() -> None:
        async with running(rt_clean.settings, monkeypatch, Gateway()) as ac:
            async with server.state.pool.acquire() as c:
                bkey = await create_key(c, "bridge-f3-3", ["read", "write", "sealed", "nijika"])
                bid = await nijika_bridge.enqueue_task(
                    c, server.state.sealer, task_kind="agent_note", prompt="执行有副作用后台操作",
                    sender="subconscious", priority="high", job="subconscious",
                    context={"wake": {"trusted_input": True}},
                )
            hdr = {"Authorization": f"Bearer {bkey}"}

            await ac.post("/api/nijika/bridge/hello", headers=hdr, json={"worker_boot_id": "boot-1", "host": "wsl"})
            polled = await ac.post("/api/nijika/bridge/poll", headers=hdr, json={"worker_boot_id": "boot-1", "lane": "subconscious", "wait_sec": 0})
            assert polled.json()["task"]["task_id"] == bid

            await ac.post("/api/nijika/bridge/progress", headers=hdr, json={"task_id": bid, "worker_boot_id": "boot-1", "tool_start": {"tool": "terminal"}})

            await ac.post("/api/nijika/bridge/hello", headers=hdr, json={"worker_boot_id": "boot-2", "host": "wsl"})
            reaper = getattr(nijika_bridge, "reap_expired_inbox_leases", None)
            if callable(reaper):
                await reaper(server.state.pool, server.state.sealer)

            re_poll = await ac.post("/api/nijika/bridge/poll", headers=hdr, json={"worker_boot_id": "boot-2", "lane": "subconscious", "wait_sec": 0})
            assert re_poll.json().get("task") is None, "严重违规：tools_started > 0 的有副作用任务在崩溃后被重复重跑！"

            async with server.state.pool.acquire() as c:
                st_out = await bg_control.status(c, server.state.sealer, bid)
            assert st_out.get("bridge_status") == "error" and st_out.get("receipt", {}).get("state") == "unknown", (
                f"现网反例：有副作用后台任务崩溃后永久僵死在 {st_out}，未生成 unknown 回执！"
            )

    rt_clean.run(_attack())


class CrossMachineLeaseMachine(
    __import__("hypothesis.stateful", fromlist=["RuleBasedStateMachine"]).RuleBasedStateMachine
):
    """Wave 1 跨机租约恢复随机状态机：经真实 nijika_bridge HTTP 路由驱动多代 boot_id 切换、副作用崩溃、僵尸晚归与 3 次熔断。"""

    def __init__(self) -> None:
        super().__init__()
        import httpx
        from starlette.applications import Starlette
        from tests.runtime_invariants._pg_runtime import get_pg_runtime
        from hakoniwa import http_core
        from hakoniwa.auth import Authenticator

        self.rt = get_pg_runtime()
        self.rt.reset()
        http_core.state.pool = self.rt.pool
        http_core.state.sealer = self.rt.sealer
        http_core.state.settings = self.rt.settings
        http_core.state.auth = Authenticator(self.rt.pool, self.rt.settings, None)
        http_core.state.brain = None
        bkey = self.rt.run(self.rt.create_bridge_key("lease-sm-key"))
        self.hdr = {"Authorization": f"Bearer {bkey}"}
        self.app = Starlette(routes=nijika_bridge.build_routes())
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url="http://testserver")
        self.boot_gen = 1
        self.active_boot = "boot-g1"
        self.stale_boots: list[str] = []
        self.side_effect_tasks: set[int] = set()
        self.claim_history: dict[int, int] = {}
        r = self.rt.run(self.client.post("/api/nijika/bridge/hello", headers=self.hdr, json={"worker_boot_id": self.active_boot, "host": "wsl"}))
        assert r.status_code == 200, f"现网缺失 /api/nijika/bridge/hello 跨机租约握手路由 (status={r.status_code})"

    def teardown(self) -> None:
        if hasattr(self, "client"):
            self.rt.run(self.client.aclose())

    @__import__("hypothesis.stateful", fromlist=["rule"]).rule(kind=st.sampled_from(["user_chat", "subconscious"]))
    def enqueue_work(self, kind: str) -> None:
        async def _enq() -> int:
            async with self.rt.pool.acquire() as c, c.transaction():
                if kind == "user_chat":
                    rid = await c.fetchval("INSERT INTO butler_runs(job, trigger, model, status) VALUES ('ask', 'owner', 'hermes-nijika', 'running') RETURNING id")
                    return await nijika_bridge.enqueue_task(c, self.rt.sealer, task_kind="user_chat", prompt="chat", run_id=rid, context={"chat_thread_id": 901})
                return await nijika_bridge.enqueue_task(c, self.rt.sealer, task_kind="agent_note", prompt="sub", sender="subconscious", job="subconscious", context={"wake": {"trusted_input": True}})
        tid = self.rt.run(_enq())
        self.claim_history[tid] = 0

    @__import__("hypothesis.stateful", fromlist=["rule"]).rule(start_tool=st.booleans())
    def claim_and_maybe_start_tool(self, start_tool: bool) -> None:
        r = self.rt.run(self.client.post("/api/nijika/bridge/poll", headers=self.hdr, json={"worker_boot_id": self.active_boot, "host": "wsl", "lane": "all", "wait_sec": 0}))
        task = r.json().get("task")
        if not task:
            return
        tid = int(task["task_id"])
        assert tid not in self.side_effect_tasks, f"已产生副作用任务 #{tid} 被违规重跑！"
        self.claim_history[tid] = self.claim_history.get(tid, 0) + 1
        assert self.claim_history[tid] <= 3, f"连续撞崩任务 #{tid} 超过 3 次熔断阈值仍被认领！"
        if start_tool:
            pr = self.rt.run(self.client.post("/api/nijika/bridge/progress", headers=self.hdr, json={"task_id": tid, "worker_boot_id": self.active_boot, "tool_start": {"tool": "terminal"}}))
            assert pr.status_code == 200
            self.side_effect_tasks.add(tid)

    @__import__("hypothesis.stateful", fromlist=["rule"]).rule()
    def reboot_worker_and_fence_zombie(self) -> None:
        self.stale_boots.append(self.active_boot)
        self.boot_gen += 1
        self.active_boot = f"boot-g{self.boot_gen}"
        r = self.rt.run(self.client.post("/api/nijika/bridge/hello", headers=self.hdr, json={"worker_boot_id": self.active_boot, "host": "wsl"}))
        assert r.status_code == 200
        if self.claim_history and self.stale_boots:
            any_tid = next(iter(self.claim_history))
            late = self.rt.run(self.client.post("/api/nijika/bridge/progress", headers=self.hdr, json={"task_id": any_tid, "worker_boot_id": self.stale_boots[0], "phase": "thinking"}))
            assert late.status_code in (409, 400, 404) or late.json().get("stale_boot_lease") is True or not late.json().get("ok", True)


@pytest.mark.wave1_target
class TestCrossMachineLeaseStateMachine(CrossMachineLeaseMachine.TestCase):
    settings = STATE_MACHINE_SETTINGS
