"""属性测试族 4：事件流 SSE、AG-UI 协议、行动生命周期与游标状态机。

覆盖历史 Bug 家族：
- 空间 SSE 广播缓冲代际切换、慢消费者溢出与 limit 截断静默丢号（streams.py）
- AG-UI 事件流 START/END 配对与工具泄漏（brain/stream.py）
- 行动生命周期已生效副作用误重试（action_lifecycle.py）
- 游标比较混合 aware/naive 时间戳崩溃（events.py）
- 定时调度槽位在跨日补跑窗口出现空洞（brain/schedule.py）
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from hypothesis import given, settings as h_settings, strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, rule

from hakoniwa import action_lifecycle, events, streams
from hakoniwa.brain import schedule as brain_schedule, stream as agui_stream


# ---------- 1. Stateful Machine: 空间 SSE 广播与断号检测 ----------

class SpaceStreamCursorMachine(RuleBasedStateMachine):
    """模拟发布事件、客户端按游标追帧（含不同 limit）、服务端重启换代：
    核心不变量：若 recent_space_events_checked 返回 needs_resync=False，
    客户端拼接到的事件序列必须与真实已发布事件 (last_seq, current_seq] 无间隙、无遗漏、严格一致！"""

    def __init__(self) -> None:
        super().__init__()
        streams.reset_space_generation("pbtgen01")
        self.published: list[tuple[str, int, str]] = []  # (gen, seq, kind)
        self.client_cursor: str = f"{streams.space_generation()}:0"
        self.client_seen_seqs: list[int] = []
        self.client_gen: str = streams.space_generation()
        self.had_resync: bool = False

    @rule(kind=st.sampled_from(["resource_changed", "music_changed", "desk_changed"]))
    def publish(self, kind: str) -> None:
        ev = streams.publish_space_event(kind, {"n": len(self.published)})
        self.published.append((ev["gen"], ev["id"], kind))

    @rule()
    def server_restart_new_generation(self) -> None:
        streams.reset_space_generation()
        self.published.clear()

    @rule(limit=st.integers(min_value=1, max_value=3))
    def client_catchup(self, limit: int) -> None:
        rows, needs_resync = streams.recent_space_events_checked(self.client_cursor, limit=limit)
        cur_gen = streams.space_generation()
        parsed_gen, parsed_seq = streams.parse_space_cursor(self.client_cursor)
        if needs_resync:
            self.had_resync = True
            self.client_gen = cur_gen
            latest_seq = self.published[-1][1] if self.published else 0
            self.client_cursor = f"{cur_gen}:{latest_seq}"
            self.client_seen_seqs = []
            return

        # 若声称不需要 resync，则不能有代际漂移，也不能跳过任何未读序号！
        if parsed_gen and parsed_gen != cur_gen:
            raise AssertionError(f"跨代际 {parsed_gen} -> {cur_gen} 竟返回 needs_resync=False！")
        expected_seqs = [seq for g, seq, _ in self.published if g == cur_gen and seq > parsed_seq]
        got_seqs = [r["id"] for r in rows]
        assert got_seqs == expected_seqs, (
            f"静默丢号！needs_resync=False 但期望追齐 {expected_seqs}，实际只拿到 {got_seqs}（limit={limit}）"
        )
        if rows:
            self.client_cursor = rows[-1]["cursor"]
            self.client_seen_seqs.extend(got_seqs)

    @invariant()
    def cursor_parser_never_crashes(self) -> None:
        g, s = streams.parse_space_cursor(self.client_cursor)
        assert (g is None or isinstance(g, str)) and isinstance(s, int)


TestSpaceStreamCursor = SpaceStreamCursorMachine.TestCase
TestSpaceStreamCursor.settings = h_settings(max_examples=40, stateful_step_count=15, deadline=None)


@given(
    n_events=st.integers(min_value=2, max_value=15),
    limit=st.integers(min_value=1, max_value=10),
)
def test_space_stream_catchup_never_silently_drops_events_under_limit(n_events, limit):
    """不变量：当未读事件数超过 limit 时，recent_space_events_checked 必须返回 needs_resync=True，绝不可静默丢弃前段序号！"""
    gen = streams.reset_space_generation("pbtlim01")
    cursor0 = f"{gen}:0"
    for i in range(n_events):
        streams.publish_space_event("resource_changed", {"i": i})
    rows, needs_resync = streams.recent_space_events_checked(cursor0, limit=limit)
    if n_events > limit:
        assert needs_resync is True, f"发布了 {n_events} 条事件，limit={limit} 却返回 needs_resync=False（静默丢号）！"
    else:
        assert needs_resync is False
        assert [r["id"] for r in rows] == list(range(1, n_events + 1))


@given(raw_cursor=st.text(max_size=40))
def test_parse_space_cursor_never_crashes_on_unicode(raw_cursor):
    """不变量：parse_space_cursor 对任意来自 HTTP Last-Event-ID 头的字符串（含 Unicode 上标数字 '²'）永不抛异常。"""
    g, s = streams.parse_space_cursor(raw_cursor)
    assert (g is None or isinstance(g, str)) and isinstance(s, int)


# ---------- 2. AG-UI 事件流协议配对不变量 ----------

@given(
    tool_names=st.lists(st.sampled_from(["search", "read", "write"]), min_size=1, max_size=4),
    finish_while_tools_open=st.booleans(),
    final_status=st.sampled_from(["done", "failed"]),
)
def test_agui_events_protocol_pairing_and_closing_invariants(tool_names, finish_while_tools_open, final_status):
    """不变量：任意快照序列经 agui_events 转换后：
    1) 每个 TOOL_CALL_START(id) 必须有唯一对应的 TOOL_CALL_END(id)，同 step 并行同名工具不碰撞；
    2) 在 RUN_FINISHED / RUN_ERROR 发出前，所有已打开的文本与工具调用必须全部闭合！"""
    state: dict = {}
    prev = None
    all_events: list[dict] = []

    # 快照 1：step=1 处于 active_tool（或连续两个同名工具写入 tool_log）
    snap1 = {
        "id": "r1",
        "status": "running",
        "live": {
            "partial_text": "开始处理",
            "phase": "tool",
            "active_tool": {"step": 1, "name": tool_names[0], "label": "L0"},
        },
        "tool_log": [],
    }
    all_events.extend(agui_stream.agui_events(prev, snap1, state))
    prev = snap1

    # 快照 2：要么在 active_tool 未完成时直接结束，要么在同 step 记录全部工具完成
    snap2 = {
        "id": "r1",
        "status": final_status,
        "answer": "开始处理，完毕",
        "live": {"phase": "done"},
        "tool_log": (
            []
            if finish_while_tools_open
            else [{"step": 1, "name": n, "label": f"L{i}", "ok": True} for i, n in enumerate(tool_names)]
        ),
    }
    all_events.extend(agui_stream.agui_events(prev, snap2, state))

    # 校验 AG-UI 协议状态机语法
    started = 0
    ended = 0
    open_msgs: set[str] = set()
    open_tools: set[str] = set()
    started_tool_count = 0

    for ev in all_events:
        t = ev["type"]
        if t == "RUN_STARTED":
            started += 1
        elif t == "TEXT_MESSAGE_START":
            assert ev["messageId"] not in open_msgs
            open_msgs.add(ev["messageId"])
        elif t == "TEXT_MESSAGE_END":
            assert ev["messageId"] in open_msgs
            open_msgs.remove(ev["messageId"])
        elif t == "TOOL_CALL_START":
            assert ev["toolCallId"] not in open_tools, f"toolCallId 碰撞: {ev['toolCallId']}"
            open_tools.add(ev["toolCallId"])
            started_tool_count += 1
        elif t == "TOOL_CALL_END":
            assert ev["toolCallId"] in open_tools, f"未开启的 TOOL_CALL_END: {ev['toolCallId']}"
            open_tools.remove(ev["toolCallId"])
        elif t in ("RUN_FINISHED", "RUN_ERROR"):
            assert not open_msgs, f"终态事件 {t} 前存在未闭合文本消息: {open_msgs}"
            assert not open_tools, f"终态事件 {t} 前存在未闭合工具调用: {open_tools}"
            ended += 1

    assert started == 1 and ended == 1
    if not finish_while_tools_open:
        assert started_tool_count == len(tool_names), (
            f"同 step 调用 {len(tool_names)} 个工具 ({tool_names}) 却只发出了 {started_tool_count} 个 TOOL_CALL_START"
        )


# ---------- 3. Action Lifecycle 副作用自动重试红线 ----------

@given(
    effect_state=st.sampled_from(["submitted", "unknown", "applied", "compensated"]),
    action_kind=st.sampled_from(["note", "task", "mail", "pay", "delete", "permission"]),
    retry_count=st.integers(min_value=0, max_value=5),
)
def test_action_lifecycle_forbids_auto_retry_on_committed_or_uncertain_effects(
    effect_state, action_kind, retry_count
):
    """不变量：任何处于 submitted / unknown / applied / compensated 的动作绝不允许自动重试。"""
    ok, _reason = action_lifecycle.can_auto_retry(
        {"effect_state": effect_state, "action_kind": action_kind, "retry_count": retry_count}
    )
    assert ok is False, (
        f"危险放行！effect_state={effect_state!r}, action_kind={action_kind!r} 竟返回 can_auto_retry=True！"
    )


# ---------- 4. Events 游标排序抗 aware/naive 混用 ----------

@given(
    year=st.integers(min_value=2024, max_value=2026),
    month=st.integers(min_value=1, max_value=12),
    day=st.integers(min_value=1, max_value=28),
    hour=st.integers(min_value=0, max_value=23),
)
def test_events_earlier_cursor_handles_mixed_aware_and_naive_iso(year, month, day, hour):
    """不变量：earlier_cursor 对混合 aware (带 Z/+00:00) 与 naive ISO 时间戳永不抛 TypeError，且满足对称性。"""
    import base64

    raw_aware = f"{year:04d}-{month:02d}-{day:02d}T{hour:02d}:00:00+00:00|1|10"
    raw_naive = f"{year:04d}-{month:02d}-{day:02d}T{hour:02d}:30:00|1|20"
    c_aware = base64.urlsafe_b64encode(raw_aware.encode()).decode().rstrip("=")
    c_naive = base64.urlsafe_b64encode(raw_naive.encode()).decode().rstrip("=")
    e1 = events.earlier_cursor(c_aware, c_naive)
    e2 = events.earlier_cursor(c_naive, c_aware)
    assert e1 == c_aware
    assert e2 == c_aware


# ---------- 6. Brain Schedule 年度补跑窗口连续性 ----------

@given(
    day=st.integers(min_value=2, max_value=5),
    hour=st.integers(min_value=0, max_value=23),
    minute=st.integers(min_value=0, max_value=59),
)
def test_brain_schedule_yearly_catchup_window_has_no_morning_hole(day, hour, minute):
    """不变量：年度任务在 1 月 2–5 日补跑窗口内任意时刻（含凌晨 0–9 点）都应返回有效槽位，与 monthly 补跑窗口一致无空洞。"""
    dt = datetime(2026, 1, day, hour, minute, tzinfo=timezone(timedelta(hours=9)))
    s = brain_schedule.slot("yearly", dt)
    assert s == "2026", f"yearly 补跑窗口在 {dt.isoformat()} 出现空洞，返回 {s!r}"
