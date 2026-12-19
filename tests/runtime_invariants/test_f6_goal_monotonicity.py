"""家族 6：用户目标更新单调性属性测试（INV-6.1 ~ INV-6.3）。

覆盖：
1. bg_control._subtract 前缀扣减代数性质（任意前缀确认序列无重无漏、全确认归空、空确认恒等）；
2. Hypothesis RuleBasedStateMachine 驱动真实 PostgreSQL bg_control 状态机：
   - goal_rev 严格单调递增（每次成功 amend +1），stop 或终态后绝对冻结；
   - pending 阶段改写在认领瞬间并入 claim_prompt 并清空 pending_steer，后续 progress 零重发；
   - 5 态回执（not_started / partial / started / completed / unknown）与 blocked 门禁拦截计数精确无误；
   - stale 标签完备性与无假阳性（仅当 done 且存在未消费改写时标 stale=True 并前置告警标签）。
"""

from __future__ import annotations

from typing import Any

import pytest
from hypothesis import given, settings, strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, rule

from tests.runtime_invariants._pg_runtime import PgRuntime, get_pg_runtime, STATE_MACHINE_SETTINGS
from hakoniwa import bg_control, nijika_bridge

_NOTE_CHARS = st.characters(whitelist_categories=("L", "N", "P"), blacklist_characters="\r\n")
_NOTE_STRATEGY = st.text(alphabet=_NOTE_CHARS, min_size=1, max_size=30).map(str.strip).filter(bool)


@pytest.mark.locked_regression
@settings(max_examples=80, deadline=None)
@given(
    notes=st.lists(_NOTE_STRATEGY, min_size=1, max_size=8),
    ack_count=st.integers(min_value=0, max_value=8),
)
def test_steer_prefix_subtraction_algebraic_properties(notes: list[str], ack_count: int) -> None:
    """INV-6.2：任意单行改写序列 S_1..S_k，确认前 m 条后 _subtract 精确返回 S_{m+1}..S_k。"""
    k = min(ack_count, len(notes))
    current = "\n".join(notes)
    acked = "\n".join(notes[:k])
    rem = bg_control._subtract(current, acked)  # noqa: SLF001
    expected = "\n".join(notes[k:])
    assert rem == expected, f"前缀扣减失准: current={current!r}, acked={acked!r}, got={rem!r}, exp={expected!r}"
    assert bg_control._subtract(current, current) == ""  # noqa: SLF001
    assert bg_control._subtract(current, "") == current  # noqa: SLF001


class BgControlGoalMachine(RuleBasedStateMachine):
    """在真实 PG 上随机交错 amend / claim / progress(tool_start, tool_done, blocked, ack) / stop / complete。"""

    def __init__(self) -> None:
        super().__init__()
        self.rt = get_pg_runtime()
        self.rt.reset()
        self.task_id = self.rt.run(self._init_bg_task())
        self.phase = "pending"  # pending | claimed | done | cancelled | error
        self.expected_rev = 1
        self.stop_requested = False
        self.post_claim_notes: list[str] = []
        self.acked_count = 0
        self.tools_started = 0
        self.tools_done = 0
        self.blocked = 0
        self.in_flight = ""

    async def _init_bg_task(self) -> int:
        async with self.rt.pool.acquire() as c:
            return await nijika_bridge.enqueue_task(
                c, self.rt.sealer, task_kind="agent_note", prompt="初始调研目标",
                sender="subconscious", priority="high", job="subconscious",
                context={"wake": {"trusted_input": True}},
            )

    @rule(note=_NOTE_STRATEGY)
    def amend_goal(self, note: str) -> None:
        async def _do() -> dict[str, Any]:
            async with self.rt.pool.acquire() as c, c.transaction():
                return await bg_control.amend(c, self.task_id, note)
        res = self.rt.run(_do())
        if self.phase not in ("pending", "claimed") or self.stop_requested:
            assert res["ok"] is False
        else:
            assert res["ok"] is True
            self.expected_rev += 1
            assert res["goal_rev"] == self.expected_rev
            if self.phase == "claimed":
                self.post_claim_notes.append(note)

    @rule()
    def claim_if_pending(self) -> None:
        res = self.rt.run(nijika_bridge.poll_and_claim(self.rt.pool, self.rt.sealer, host="wsl", wait_sec=0.0, lane="subconscious"))
        task = res.get("task")
        if self.phase == "pending":
            assert task is not None and int(task["task_id"]) == self.task_id
            if self.expected_rev > 1:
                assert f"第 {self.expected_rev} 版" in task["prompt"]
            self.phase = "claimed"
            # 开工前合并后，首次 progress 不得再重复吐出 steer_text
            p = self.rt.run(nijika_bridge.apply_progress(self.rt.pool, None, {"task_id": self.task_id, "steer_ack_mode": True}))
            assert "steer_text" not in p
        else:
            assert task is None

    @rule(kind=st.sampled_from(["start", "done_ok", "done_blocked", "ack_one"]))
    def report_progress(self, kind: str) -> None:
        if self.phase != "claimed":
            return
        acked_str = "\n".join(self.post_claim_notes[: self.acked_count])
        body: dict[str, Any] = {"task_id": self.task_id, "steer_ack_mode": True, "acked_steer": acked_str}
        if kind == "start":
            body["tool_start"] = {"tool": "web_search"}
            self.tools_started += 1
            self.in_flight = "web_search"
        elif kind == "done_ok" and self.in_flight:
            body["tool_done"] = {"id": f"call-{self.tools_done}", "tool": self.in_flight, "ok": True}
            self.tools_done += 1
            self.in_flight = ""
        elif kind == "done_blocked" and self.in_flight:
            body["tool_done"] = {"id": f"blocked-{self.blocked}", "tool": self.in_flight, "ok": False}
            self.blocked += 1
            self.in_flight = ""
        elif kind == "ack_one" and self.acked_count < len(self.post_claim_notes) and not self.stop_requested:
            self.acked_count += 1
            body["acked_steer"] = "\n".join(self.post_claim_notes[: self.acked_count])

        out = self.rt.run(nijika_bridge.apply_progress(self.rt.pool, None, body))
        assert out["cancel_requested"] is self.stop_requested
        if not self.stop_requested:
            expected_rem = "\n".join(self.post_claim_notes[self.acked_count :])
            assert out.get("steer_text", "") == expected_rem

    @rule()
    def request_stop(self) -> None:
        async def _do() -> dict[str, Any]:
            async with self.rt.pool.acquire() as c, c.transaction():
                return await bg_control.stop(c, self.task_id)
        res = self.rt.run(_do())
        if self.phase == "pending":
            assert res["ok"] is True and res["receipt"]["state"] == "not_started"
            self.phase = "cancelled"
            self.stop_requested = True
        elif self.phase == "claimed":
            assert res["ok"] is True and res["state"] == "stopping"
            self.stop_requested = True
        else:
            assert res["ok"] is False

    @rule(raw_status=st.sampled_from(["done", "cancelled", "error"]))
    def finish_task(self, raw_status: str) -> None:
        if self.phase != "claimed":
            return
        acked_str = "\n".join(self.post_claim_notes[: self.acked_count])
        unconsumed = "\n".join(self.post_claim_notes[self.acked_count :])
        self.rt.run(
            nijika_bridge.complete_task(
                self.rt.pool, self.rt.sealer, None,
                {
                    "task_id": self.task_id, "status": raw_status,
                    "reply": "最终整理摘要" if raw_status != "error" else "",
                    "acked_steer": acked_str, "unconsumed_steer": unconsumed,
                },
            )
        )
        self.phase = raw_status

    @invariant()
    def goal_rev_monotonic_and_receipt_exact(self) -> None:
        async def _read() -> dict[str, Any]:
            async with self.rt.pool.acquire() as c:
                return await bg_control.status(c, self.rt.sealer, self.task_id)
        st_out = self.rt.run(_read())
        assert st_out["ok"] is True
        assert st_out["goal_rev"] == self.expected_rev

        if self.phase in ("done", "cancelled", "error"):
            rec = st_out["receipt"]
            assert rec["goal_rev"] == self.expected_rev
            assert rec["tools_done"] == self.tools_done
            assert rec["blocked_calls"] == self.blocked
            has_leftover = self.acked_count < len(self.post_claim_notes)
            if self.phase == "done":
                assert rec["state"] == "completed"
                assert bool(rec.get("stale")) is has_leftover
                if has_leftover:
                    assert st_out.get("kept_summary", "").startswith("〔这是改目标之前那版的结果")
                else:
                    assert not st_out.get("kept_summary", "").startswith("〔这是改目标之前那版的结果")
            elif self.phase == "cancelled":
                exp_state = "started" if self.in_flight else ("partial" if self.tools_done > 0 else "not_started")
                assert rec["state"] == exp_state
            else:
                assert rec["state"] == "unknown"


@pytest.mark.locked_regression
class TestBgControlGoalStateMachine(BgControlGoalMachine.TestCase):
    settings = STATE_MACHINE_SETTINGS
