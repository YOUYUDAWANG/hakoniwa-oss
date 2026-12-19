"""家族 2：取消与撤回不变量属性测试（INV-2.1 ~ INV-2.5）。

覆盖：
1. 排队中/运行中撤回 + 晚到 complete(status='done') / steer 绝不复活、绝不外发孤儿消息、绝不残留 busy 指针；
2. 非本人发起的 cancelled 绝不伪造「用户停下了这一轮」，无 task_id 的裸 interrupt 必拒；
3. [主动攻击 6e999d97 - Wave 1 靶标]：未取消的活跃 user_chat 在尾声收到非空 unconsumed_steer 时，
   现网静默写入已结案 butler_runs.pending_steer 吞话而不自动入队补跑下一轮！
"""

from __future__ import annotations

import importlib.util
import types
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given, settings, strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, rule

from tests.runtime_invariants._pg_runtime import WT_ROOT, PgRuntime, get_pg_runtime, STATE_MACHINE_SETTINGS
from hakoniwa import bg_control, chat_bridge_runtime, nijika_bridge


def _make_brain(rt: PgRuntime) -> chat_bridge_runtime.ChatBridgeRuntime:
    return chat_bridge_runtime.ChatBridgeRuntime(
        rt.pool, rt.sealer, None, None, rt.settings,
        today_fn=lambda: __import__("datetime").date(2026, 12, 6),
        now_fn=lambda: __import__("datetime").datetime.now(__import__("datetime").timezone.utc),
    )


async def _spawn_chat_with_subconscious(rt: PgRuntime, thread_id: int, label: str) -> tuple[int, int, int]:
    async with rt.pool.acquire() as c, c.transaction():
        await c.execute(
            "INSERT INTO chat_threads(id, title) VALUES ($1, $2) ON CONFLICT (id) DO NOTHING",
            thread_id, rt.sealer.seal(f"线程-{thread_id}"),
        )
        rid = await c.fetchval(
            "INSERT INTO butler_runs(job, trigger, model, input, status) VALUES ('ask', 'owner', 'hermes-nijika', $1, 'running') RETURNING id",
            rt.sealer.seal(label),
        )
        qid = await nijika_bridge.enqueue_task(
            c, rt.sealer, task_kind="user_chat", prompt=label, sender="owner",
            priority="urgent", run_id=rid, job="ask",
            context={"chat_thread_id": thread_id, "wake": {"trusted_input": True}},
        )
        sub_id = await nijika_bridge.enqueue_task(
            c, rt.sealer, task_kind="agent_note", prompt=f"sub-{label}", sender="subconscious",
            priority="high", job="subconscious",
            context={"tell": True, "tell_thread": thread_id, "origin_thread_id": thread_id, "origin_run_id": rid, "wake": {"trusted_input": True, "allow_silence": False}},
        )
        return int(rid), int(qid), int(sub_id)


class CancelLifecycleMachine(RuleBasedStateMachine):
    """随机交错入队、认领、取消、晚到 steer 与晚到 complete(done)，验证取消权威与零孤儿泄漏。"""

    def __init__(self) -> None:
        super().__init__()
        self.rt = get_pg_runtime()
        self.rt.reset()
        self.brain = _make_brain(self.rt)
        self.turns: list[tuple[int, int, int]] = []  # (run_id, chat_tid, sub_tid)
        self.cancelled_runs: set[int] = set()
        self.pending_cancelled_tasks: set[int] = set()
        self.seq = 0

    @rule(thread_id=st.sampled_from([1, 2]))
    def create_turn(self, thread_id: int) -> None:
        self.seq += 1
        rec = self.rt.run(_spawn_chat_with_subconscious(self.rt, thread_id, f"turn-{self.seq}"))
        self.turns.append(rec)

    @rule(lane=st.sampled_from(["chat", "subconscious"]))
    def claim_task(self, lane: str) -> None:
        res = self.rt.run(nijika_bridge.poll_and_claim(self.rt.pool, self.rt.sealer, host="wsl", wait_sec=0.0, lane=lane))
        task = res.get("task")
        if task is not None:
            assert int(task["task_id"]) not in self.pending_cancelled_tasks, "排队期已取消任务绝不可被认领！"

    @rule(idx=st.integers(min_value=0, max_value=10))
    def cancel_owner_run(self, idx: int) -> None:
        if not self.turns:
            return
        rid, qid, sub_id = self.turns[idx % len(self.turns)]
        async def _do_cancel() -> tuple[bool, str, str]:
            async with self.rt.pool.acquire() as c:
                st_before = str(await c.fetchval("SELECT bridge_status FROM nijika_inbox WHERE id=$1", qid))
            ok = await self.brain.cancel(rid)
            async with self.rt.pool.acquire() as c:
                st_after = str(await c.fetchval("SELECT bridge_status FROM nijika_inbox WHERE id=$1", qid))
            return ok, st_before, st_after

        ok, st_before, _ = self.rt.run(_do_cancel())
        if ok:
            self.cancelled_runs.add(rid)
            if st_before == "pending":
                self.pending_cancelled_tasks.add(qid)
                self.pending_cancelled_tasks.add(sub_id)

    @rule(idx=st.integers(min_value=0, max_value=10), late_steer=st.sampled_from(["", "追加一句被取消后的插话"]))
    def late_complete_or_steer(self, idx: int, late_steer: str) -> None:
        if not self.turns:
            return
        rid, qid, sub_id = self.turns[idx % len(self.turns)]
        if rid in self.cancelled_runs:
            # 已取消回合严禁再接受新 steer
            assert self.rt.run(nijika_bridge.queue_steer(self.rt.pool, rid, "试图插话")) is False
        self.rt.run(
            nijika_bridge.complete_task(
                self.rt.pool, self.rt.sealer, self.brain,
                {"task_id": qid, "run_id": rid, "status": "done", "reply": "晚到的长篇回复", "unconsumed_steer": late_steer},
            )
        )
        self.rt.run(
            nijika_bridge.complete_task(
                self.rt.pool, self.rt.sealer, self.brain,
                {"task_id": sub_id, "status": "done", "reply": "晚到的潜意识主动播报"},
            )
        )

    @invariant()
    def cancelled_runs_never_revive_or_leak_orphans(self) -> None:
        if not self.cancelled_runs:
            return
        async def _verify() -> None:
            async with self.rt.pool.acquire() as c:
                for rid in self.cancelled_runs:
                    row = await c.fetchrow("SELECT status, summary FROM butler_runs WHERE id=$1", rid)
                    assert row["status"] in ("running", "cancelled"), f"已取消 run #{rid} 异常转入 {row['status']}"
                    if row["status"] == "cancelled":
                        assert (row["summary"] or "") == "", f"已取消 run #{rid} 泄漏晚到回复正文"
                    # 源回合已取消时，关联的 subconscious 绝不能向 chat_messages 投递消息，也不能触发补跑新 user_chat
                    leaked_msgs = await c.fetchval("SELECT count(*) FROM chat_messages WHERE run_id=$1", rid)
                    assert leaked_msgs == 0
                    bs = await c.fetchrow("SELECT busy_run_id, busy_task_id FROM nijika_bridge_state WHERE id=1")
                    if row["status"] == "cancelled":
                        assert bs["busy_run_id"] != rid, f"已结案取消 run #{rid} 仍残留在 busy_run_id"

        self.rt.run(_verify())


@pytest.mark.locked_regression
class TestCancelLifecycleStateMachine(CancelLifecycleMachine.TestCase):
    settings = STATE_MACHINE_SETTINGS


_DAEMON_SPEC = importlib.util.spec_from_file_location("hk_daemon_inv_test", WT_ROOT / "deploy" / "runtime" / "nijika_hermes_daemon.py")
assert _DAEMON_SPEC and _DAEMON_SPEC.loader
_DAEMON_MOD = importlib.util.module_from_spec(_DAEMON_SPEC)
_DAEMON_SPEC.loader.exec_module(_DAEMON_MOD)


@pytest.mark.locked_regression
@settings(max_examples=15, deadline=None)
@given(ext_reason=st.sampled_from(["", "eval cleanup", "daemon reload"]))
def test_unrequested_cancel_becomes_failed_not_user_stop(pg_runtime: PgRuntime, ext_reason: str) -> None:
    """INV-2.3：用户未点停止（cancel_requested=false）而桥接上报 cancelled 时，必记为 failed 而非伪造用户停止；裸 interrupt 必拒。"""
    pg_runtime.reset()

    async def _check() -> None:
        rid, qid, _ = await _spawn_chat_with_subconscious(pg_runtime, 10, "正常提问")
        await nijika_bridge.poll_and_claim(pg_runtime.pool, pg_runtime.sealer, host="wsl", wait_sec=0.0, lane="chat")
        await nijika_bridge.complete_task(
            pg_runtime.pool, pg_runtime.sealer, None,
            {"task_id": qid, "run_id": rid, "status": "cancelled", "error": ext_reason, "reply": ""},
        )
        async with pg_runtime.pool.acquire() as c:
            r = await c.fetchrow("SELECT status, error FROM butler_runs WHERE id=$1", rid)
        assert r["status"] == "failed" and r["error"] != "用户停下了这一轮"

        hit, out = [], []
        async def _w(_writer: Any, payload: dict[str, Any]) -> None:
            out.append(payload)
        fake = types.SimpleNamespace(
            active_chat_task_id=qid, active_bg_task_id=None, bg_agent=None, agent="chat", active_task_id=qid,
            _interrupted_tasks=set(), _cancelled_before_start=set(),
            _interrupt_agent=lambda a: hit.append(a), _write_jsonl=_w,
        )
        await _DAEMON_MOD.NijikaHermesDaemon._handle_interrupt(fake, None, {"cmd": "interrupt"})
        assert hit == [] and out[-1]["ok"] is False

    pg_runtime.run(_check())


@pytest.mark.wave1_target
@settings(max_examples=10, deadline=None)
@given(steer_note=st.sampled_from(["改成深色主题", "等等先别发邮件", "顺便查一下明天的日程"]))
def test_BREACH_unconsumed_steer_on_active_chat_is_dropped_without_followup(pg_runtime: PgRuntime, steer_note: str) -> None:
    """INV-2.5 [攻击 6e999d97 现网漏洞]：前台未取消对话在尾声（无后续工具调用）收到用户插话 unconsumed_steer 时，
    不得静默压在已结案 run.pending_steer 里吞掉，必须自动在同线程续排一条新的 user_chat 补跑回合！"""
    pg_runtime.reset()

    async def _attack() -> None:
        brain = _make_brain(pg_runtime)
        rid, qid, _ = await _spawn_chat_with_subconscious(pg_runtime, 77, "帮我看看今天的安排")
        await nijika_bridge.poll_and_claim(pg_runtime.pool, pg_runtime.sealer, host="wsl", wait_sec=0.0, lane="chat")
        await nijika_bridge.queue_steer(pg_runtime.pool, rid, steer_note)
        await nijika_bridge.complete_task(
            pg_runtime.pool, pg_runtime.sealer, brain,
            {"task_id": qid, "run_id": rid, "status": "done", "reply": "今天下午两点有组会。", "unconsumed_steer": steer_note},
        )
        async with pg_runtime.pool.acquire() as c:
            fu_row = await c.fetchrow(
                """SELECT id, run_id FROM nijika_inbox
                   WHERE task_kind = 'user_chat' AND bridge_status = 'pending'
                     AND id > $1 ORDER BY id LIMIT 1""",
                qid,
            )
        assert fu_row is not None, (
            f"现网 6e999d97 反例命中：用户尾声插话 {steer_note!r} 未被工具边界消费，"
            "complete_task 结束后未生成任何补跑任务（插话被静默吞掉！）"
        )
        # 进一步验证 W1-B3：续排回合若发交互卡并触发 awaiting_user_selection 空文本净停，卡片绝不可被丢弃！
        fu_tid, fu_rid = int(fu_row["id"]), int(fu_row["run_id"])
        await nijika_bridge.poll_and_claim(pg_runtime.pool, pg_runtime.sealer, host="wsl", wait_sec=0.0, lane="chat", worker_boot_id="b-fu")
        async with pg_runtime.pool.acquire() as c:
            tok = nijika_bridge.set_mcp_turn_meta({"run_id": fu_rid, "task_id": fu_tid, "lane": "chat"})
            try:
                await nijika_bridge.push_inline_card(c, pg_runtime.sealer, brain, fu_rid, {"id": "w-fu-1", "type": "widget", "prompt": "选一个"})
            finally:
                nijika_bridge.reset_mcp_turn_meta(tok)
        await nijika_bridge.complete_task(
            pg_runtime.pool, pg_runtime.sealer, brain,
            {"task_id": fu_tid, "run_id": fu_rid, "worker_boot_id": "b-fu", "status": "done", "reply": "", "end_turn_reason": "awaiting_user_selection"},
        )
        async with pg_runtime.pool.acquire() as c:
            fu_msgs = await c.fetchval("SELECT count(*) FROM chat_messages WHERE run_id=$1", fu_rid)
        assert fu_msgs == 1, f"Wave 1 W1-B3 反例：续排回合发出阻塞交互卡空文本净停后，卡片消息被静默丢弃（chat_messages={fu_msgs}）！"

    pg_runtime.run(_attack())
