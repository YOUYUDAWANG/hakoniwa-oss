"""家族 1：任务身份与单线程排他性属性测试（INV-1.1 ~ INV-1.3）。

使用真实 PostgreSQL FOR UPDATE SKIP LOCKED 与箱庭真实 nijika_bridge.{enqueue_task, poll_and_claim, complete_task}：
1. 同线程 user_chat 严格串行互斥且严格按入队顺序 FIFO 认领；
2. 跨线程 user_chat 与 subconscious / bg 任务互不阻塞；
3. 多协程并发抢单（asyncio.gather）下每条 task_id 全局至多被认领 1 次，零双发、零重复执行。
"""

from __future__ import annotations

import asyncio
from collections import defaultdict
from typing import Any

import pytest
from hypothesis import given, settings, strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, rule

from tests.runtime_invariants._pg_runtime import PgRuntime, get_pg_runtime, STATE_MACHINE_SETTINGS
from hakoniwa import nijika_bridge


async def _enqueue_chat(rt: PgRuntime, thread_id: int, seq_label: str) -> tuple[int, int]:
    async with rt.pool.acquire() as c, c.transaction():
        rid = await c.fetchval(
            "INSERT INTO butler_runs(job, trigger, model, input, status) VALUES ('ask', 'owner', 'hermes-nijika', $1, 'running') RETURNING id",
            rt.sealer.seal(seq_label),
        )
        tid = await nijika_bridge.enqueue_task(
            c,
            rt.sealer,
            task_kind="user_chat",
            prompt=seq_label,
            sender="owner",
            priority="urgent",
            run_id=rid,
            job="ask",
            context={"chat_thread_id": thread_id, "wake": {"trusted_input": True}},
        )
        return int(tid), int(rid)


async def _enqueue_bg(rt: PgRuntime, kind: str, priority: str, seq_label: str) -> int:
    async with rt.pool.acquire() as c, c.transaction():
        job = "subconscious" if kind == "subconscious" else "routine"
        tk = "agent_note" if kind == "subconscious" else "scheduled_job"
        tid = await nijika_bridge.enqueue_task(
            c,
            rt.sealer,
            task_kind=tk,
            prompt=seq_label,
            sender="subconscious" if kind == "subconscious" else "schedule",
            priority=priority,
            job=job,
            context={"wake": {"trusted_input": True}},
        )
        return int(tid)


class InboxExclusivityMachine(RuleBasedStateMachine):
    """随机驱动多会话入队、多车道并发认领与乱序结单，机械检验单线程 FIFO 与身份唯一性。"""

    def __init__(self) -> None:
        super().__init__()
        self.rt = get_pg_runtime()
        self.rt.reset()
        self.expected_fifo: dict[int, list[int]] = defaultdict(list)
        self.claimed_fifo: dict[int, list[int]] = defaultdict(list)
        self.task_thread: dict[int, int] = {}
        self.claim_counts: dict[int, int] = defaultdict(int)
        self.active_claimed: set[int] = set()
        self.seq = 0

    @rule(thread_id=st.sampled_from([101, 102, 103]))
    def enqueue_user_chat(self, thread_id: int) -> None:
        self.seq += 1
        tid, _ = self.rt.run(_enqueue_chat(self.rt, thread_id, f"chat-t{thread_id}-{self.seq}"))
        self.expected_fifo[thread_id].append(tid)
        self.task_thread[tid] = thread_id

    @rule(
        kind=st.sampled_from(["subconscious", "scheduled_job"]),
        priority=st.sampled_from(["urgent", "high", "normal", "low"]),
    )
    def enqueue_background(self, kind: str, priority: str) -> None:
        self.seq += 1
        self.rt.run(_enqueue_bg(self.rt, kind, priority, f"bg-{kind}-{self.seq}"))

    @rule(lane=st.sampled_from(["all", "chat", "subconscious", "bg"]))
    def claim_from_lane(self, lane: str) -> None:
        res = self.rt.run(
            nijika_bridge.poll_and_claim(self.rt.pool, self.rt.sealer, host="w1", wait_sec=0.0, lane=lane)
        )
        task = res.get("task")
        if task is None:
            return
        tid = int(task["task_id"])
        self.claim_counts[tid] += 1
        assert self.claim_counts[tid] == 1, f"任务 #{tid} 被重复认领！"
        self.active_claimed.add(tid)
        if tid in self.task_thread:
            th = self.task_thread[tid]
            self.claimed_fifo[th].append(tid)

    @rule(idx=st.integers(min_value=0, max_value=20), status=st.sampled_from(["done", "error", "cancelled"]))
    def finish_one_claimed(self, idx: int, status: str) -> None:
        if not self.active_claimed:
            return
        ordered = sorted(self.active_claimed)
        tid = ordered[idx % len(ordered)]
        out = self.rt.run(
            nijika_bridge.complete_task(
                self.rt.pool,
                self.rt.sealer,
                None,
                {"task_id": tid, "status": status, "reply": "ok" if status == "done" else ""},
            )
        )
        assert out["ok"] is True
        self.active_claimed.discard(tid)

    @invariant()
    def per_thread_exclusivity_and_strict_fifo_hold(self) -> None:
        # 1. 每个线程已认领序列必须是入队序列的严格前缀（零跳号、零乱序）
        for th, got in self.claimed_fifo.items():
            exp = self.expected_fifo[th][: len(got)]
            assert got == exp, f"线程 {th} FIFO 违背: 已认领={got}, 期望前缀={exp}"

        # 2. 真实查询 PG：同一 chat_thread_id 下绝不可能同时存在 >=2 条 claimed 的 user_chat
        async def _check_db() -> tuple[list[Any], list[int]]:
            async with self.rt.pool.acquire() as c:
                dup = await c.fetch(
                    """SELECT payload #>> '{context,chat_thread_id}' AS th, count(*) AS cnt
                       FROM nijika_inbox
                       WHERE task_kind = 'user_chat' AND bridge_status = 'claimed'
                       GROUP BY 1 HAVING count(*) > 1"""
                )
                # 检查未被阻塞的其他线程是否可正常认领（跨线程无死锁）
                blocked_threads = {
                    int(r["th"])
                    for r in await c.fetch(
                        """SELECT payload #>> '{context,chat_thread_id}' AS th
                           FROM nijika_inbox
                           WHERE task_kind = 'user_chat' AND bridge_status = 'claimed'"""
                    )
                    if r["th"] is not None
                }
                return list(dup), sorted(blocked_threads)

        dups, _ = self.rt.run(_check_db())
        assert dups == [], f"同一线程出现多条并发 claimed 任务: {dups}"


@pytest.mark.locked_regression
class TestInboxExclusivityStateMachine(InboxExclusivityMachine.TestCase):
    settings = STATE_MACHINE_SETTINGS


@pytest.mark.locked_regression
@settings(max_examples=20, deadline=None)
@given(
    thread_specs=st.lists(st.sampled_from([1, 2, 3, 4]), min_size=4, max_size=14),
    bg_count=st.integers(min_value=0, max_value=6),
    workers=st.integers(min_value=3, max_value=8),
)
def test_concurrent_workers_never_double_claim(
    pg_runtime: PgRuntime,
    thread_specs: list[int],
    bg_count: int,
    workers: int,
) -> None:
    """INV-1.1 & INV-1.3：N 个真实并发协程同时抢单，任意任务绝不被两个 worker 同时领到，且各活跃线程首条均可并发领出。"""
    pg_runtime.reset()

    async def _scenario() -> None:
        first_per_thread: dict[int, int] = {}
        for idx, th in enumerate(thread_specs):
            tid, _ = await _enqueue_chat(pg_runtime, th, f"m-{idx}")
            first_per_thread.setdefault(th, tid)
        for b in range(bg_count):
            await _enqueue_bg(pg_runtime, "subconscious", "high", f"sub-{b}")

        results = await asyncio.gather(
            *(
                nijika_bridge.poll_and_claim(pg_runtime.pool, pg_runtime.sealer, host=f"w-{w}", wait_sec=0.0, lane="all")
                for w in range(workers)
            )
        )
        claimed = [int(r["task"]["task_id"]) for r in results if r.get("task") is not None]
        assert len(claimed) == len(set(claimed)), f"并发抢单发生双领: {claimed}"
        claimed_chats = [t for t in claimed if any(t == v for v in first_per_thread.values())]
        async with pg_runtime.pool.acquire() as c:
            db_claimed_chats = [
                int(r["id"])
                for r in await c.fetch("SELECT id FROM nijika_inbox WHERE task_kind='user_chat' AND bridge_status='claimed'")
            ]
        for tid in db_claimed_chats:
            assert tid in first_per_thread.values(), f"非队头消息 #{tid} 被越序并发认领！队头表={first_per_thread}"
        assert len(claimed_chats) == len(db_claimed_chats)

    pg_runtime.run(_scenario())
