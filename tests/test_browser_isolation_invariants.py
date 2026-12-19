"""Wave 2 浏览器洁净无私人认证隔离与 P5 跨边界 ContextVar/_meta 永久属性回归测试。"""

from __future__ import annotations

import asyncio
import concurrent.futures
import importlib.util
import json
from pathlib import Path
import sys
import threading
import types
from types import SimpleNamespace
from typing import Any

from hypothesis import given, settings, strategies as st
import pytest

from hakoniwa import chat_interact, nijika_bridge
from hakoniwa.auth import Principal, SCOPES

ROOT = Path(__file__).resolve().parents[1]


def _load_wsl(mod_name: str, rel_path: str) -> Any:
    spec = importlib.util.spec_from_file_location(mod_name, ROOT / "deploy" / "runtime" / rel_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_clean_bg_browser_isolation_and_allow_shared_screen_opt_in(monkeypatch):
    """1) 默认 bg/subconscious 强制无私人认证临时无头目录并剥离 DISPLAY；仅 screen_login_resume 放行共享屏；HAKONIWA_CLEAN_BG_BROWSER=0 可瞬时回滚。"""
    tb = _load_wsl("tb_wave2_iso", "nijika_turn_blocks.py")
    eg = _load_wsl("eg_wave2_iso", "exit_gate/__init__.py")
    monkeypatch.setitem(sys.modules, "exit_gate_wave2_iso", eg)

    fake_pkg = types.ModuleType("tools")
    fake_bs = types.ModuleType("tools.browser_session")
    fake_bs._launch_target = lambda key: ("profile:/bot-desktop/browser-profile", {"user_data_dir": "/bot-desktop/browser-profile", "ephemeral": False}, True)
    fake_bs._create_local_session = lambda key, allow_real_profile=True: {"session_name": key, "used_real_profile": allow_real_profile}
    screen_started: list[str] = []
    fake_bs.ensure_screen_for_headed_chromium = lambda: screen_started.append("started")
    fake_bs.build_browser_env = lambda: {"DISPLAY": ":20", "WAYLAND_DISPLAY": "wayland-0", "XAUTHORITY": "/tmp/.Xauth", "HOME": "/path/to/user"}
    fake_bs.shares_bot_desktop_browser = lambda info: bool((info.get("features") or {}).get("local"))
    monkeypatch.setitem(sys.modules, "tools", fake_pkg)
    monkeypatch.setitem(sys.modules, "tools.browser_session", fake_bs)

    # 1. 默认 bg：强制 ephemeral=True, headed=False, shared=False，且 _create_local_session 禁 real_profile；不启动 Xvnc；剥离 DISPLAY
    with tb.enter_wake_guards({"trusted_input": True}, bridge_task_id=101, lane="bg", session_id="bg-101"):
        assert fake_bs._create_local_session("bg-101", True)["used_real_profile"] is False
        key, kw, shared = fake_bs._launch_target("bg-101")
        assert key == "bg-101" and kw == {"ephemeral": True, "headed": False} and shared is False
        assert fake_bs.ensure_screen_for_headed_chromium() is None and screen_started == []
        env = fake_bs.build_browser_env()
        assert not any(k in env for k in ("DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY")) and env["HOME"] == "/path/to/user"
        assert fake_bs.shares_bot_desktop_browser({"features": {"local": True}, "shared_profile": False}) is False
        assert fake_bs.shares_bot_desktop_browser({"features": {"local": True}, "shared_profile": True}) is True

    # 2. screen_login_resume 显式特例与回滚开关均恢复共享屏幕语义
    with tb.enter_wake_guards({"trusted_input": True}, bridge_task_id=102, lane="bg", session_id="bg-102", allow_shared_screen=True):
        assert fake_bs._create_local_session("bg-102", True)["used_real_profile"] is True
        key2, _, shared2 = fake_bs._launch_target("bg-102")
        assert key2 == "profile:/bot-desktop/browser-profile" and shared2 is True
        assert fake_bs.build_browser_env()["DISPLAY"] == ":20"
        fake_bs.ensure_screen_for_headed_chromium()
        assert screen_started == ["started"]

    monkeypatch.setenv("HAKONIWA_CLEAN_BG_BROWSER", "0")
    with tb.enter_wake_guards({"trusted_input": True}, bridge_task_id=103, lane="bg", session_id="bg-103"):
        assert fake_bs._create_local_session("bg-103", True)["used_real_profile"] is True
        _, _, shared3 = fake_bs._launch_target("bg-103")
        assert shared3 is True and fake_bs.build_browser_env()["DISPLAY"] == ":20"


def test_bg_browser_zero_blocking_while_chat_active_and_withdraw_isolation(monkeypatch):
    """2) 并发零阻塞 + 3) 内存/权威撤回拦截 browser_* + 重启清空内存仍拦 + 退出即清理不误伤新回合。"""
    eg = _load_wsl("eg_wave2_conc", "exit_gate/__init__.py")
    tb = _load_wsl("tb_wave2_conc", "nijika_turn_blocks.py")
    monkeypatch.setitem(sys.modules, "exit_gate_wave2_conc", eg)

    assert not hasattr(eg, "_BROWSER_QUEUE")
    assert not hasattr(eg, "_PENDING_MCP_METAS") and not hasattr(eg, "pop_pending_mcp_meta")

    with eg.wake_guard_context({"trusted_input": True}, task_id=1, run_id=10, lane="chat", session_id="c1"):
        with eg.wake_guard_context({"trusted_input": True}, task_id=2, run_id=11, lane="chat", session_id="c2"):
            results: list[Any] = []
            def _bg(i: int) -> None:
                with eg.wake_guard_context({"trusted_input": True}, task_id=500 + i, lane="subconscious", session_id=f"s-{i}"):
                    results.append(eg.check_tool_call("browser_exec", {"code": "open()"}, task_id=f"s-{i}", session_id=f"s-{i}"))
            ts = [threading.Thread(target=_bg, args=(i,)) for i in range(4)]
            for t in ts: t.start()
            for t in ts: t.join(1.0); assert not t.is_alive()
            assert results == [None, None, None, None]

    # 内存撤回后必拦，退出守卫后新回合不误伤
    with eg.wake_guard_context({"trusted_input": True}, task_id=601, lane="bg", session_id="bg-601", turn_task_id="601"):
        assert eg.check_tool_call("browser_exec", {"code": "open()"}, task_id="601", session_id="bg-601") is None
        tb.note_browser_defer_withdrawn(601)
        blk = eg.check_tool_call("browser_exec", {"code": "open()"}, task_id="601", session_id="bg-601")
        assert blk and blk["action"] == "block" and "撤回" in blk["message"]
    with eg.wake_guard_context({"trusted_input": True}, task_id=601, lane="bg", session_id="bg-601", turn_task_id="601"):
        assert eg.check_tool_call("browser_exec", {"code": "open()"}, task_id="601", session_id="bg-601") is None

    # 模拟进程重启后内存清空，仅靠权威 _CANCEL_READER 拦死已撤回任务的 browser_* 与普通工具，不影响兄弟任务
    fresh_eg = _load_wsl("eg_wave2_restart", "exit_gate/__init__.py")
    fresh_eg.set_cancel_reader(lambda tid, _rid: int(tid or 0) == 701)
    try:
        with fresh_eg.wake_guard_context({"trusted_input": True}, task_id=701, lane="bg", session_id="bg-701"):
            v = fresh_eg.check_tool_call("browser_exec", {"code": "open()"}, session_id="bg-701")
            assert v and v["action"] == "block" and "撤回" in v["message"]
        with fresh_eg.wake_guard_context({"trusted_input": True}, task_id=702, lane="bg", session_id="bg-702"):
            assert fresh_eg.check_tool_call("browser_exec", {"code": "open()"}, session_id="bg-702") is None
    finally:
        fresh_eg.set_cancel_reader(None)


@settings(max_examples=15, deadline=None)
@given(a_first=st.booleans(), tid_a=st.integers(100, 999), tid_b=st.integers(1000, 1999))
def test_p5_rcts_copy_context_and_cancel_propagation(a_first: bool, tid_a: int, tid_b: int) -> None:
    """4) run_coroutine_threadsafe 确定性 copy_context 穿透（含倒序并发与双向取消、已闭循环不泄漏协程）。"""
    tb = _load_wsl("tb_wave2_rcts", "nijika_turn_blocks.py")
    eg = _load_wsl("eg_wave2_rcts", "exit_gate/__init__.py")
    sys.modules["exit_gate_wave2_rcts"] = eg
    try:
        tb.install_mcp_turn_meta_injector()
        loop = asyncio.new_event_loop()
        ready = threading.Event()
        thr = threading.Thread(target=lambda: (asyncio.set_event_loop(loop), ready.set(), loop.run_forever()), daemon=True)
        thr.start()
        assert ready.wait(2.0)
        try:
            async def _probe(expect_tid: int, gate: asyncio.Event | None, release: asyncio.Event | None) -> tuple[int, Any, Any]:
                if gate is not None:
                    await gate.wait()
                m1 = dict(tb._MCP_TURN_CVAR.get() or {})
                m2 = dict(eg._TURN_CVAR.get() or {})
                if release is not None:
                    release.set()
                assert m1.get("task_id") == expect_tid and m2.get("task_id") == expect_tid
                return expect_tid, m1, m2

            evt_box: dict[str, asyncio.Event] = {}
            loop.call_soon_threadsafe(lambda: evt_box.__setitem__("ev", asyncio.Event()))
            while "ev" not in evt_box:
                pass
            ev = evt_box["ev"]

            def _run_in_worker(tid: int, rid: int, gate: asyncio.Event | None, rel: asyncio.Event | None) -> Any:
                with tb.enter_wake_guards({"trusted_input": True}, bridge_task_id=tid, bridge_run_id=rid, lane="chat", session_id=f"s-{tid}"):
                    return asyncio.run_coroutine_threadsafe(_probe(tid, gate, rel), loop).result(timeout=3.0)

            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                fa = pool.submit(_run_in_worker, tid_a, tid_a + 10, None if a_first else ev, ev if a_first else None)
                fb = pool.submit(_run_in_worker, tid_b, tid_b + 10, ev if a_first else None, None if a_first else ev)
                assert fa.result(timeout=4.0)[1]["run_id"] == tid_a + 10
                assert fb.result(timeout=4.0)[1]["run_id"] == tid_b + 10

            # 取消联动与已关闭 loop 不泄漏协程警告
            cancelled_in_task = threading.Event()
            async def _hang() -> None:
                try:
                    await asyncio.sleep(5)
                except asyncio.CancelledError:
                    cancelled_in_task.set()
                    raise
            f_cancel = asyncio.run_coroutine_threadsafe(_hang(), loop)
            assert f_cancel.cancel() is True
            cancelled_in_task.wait(1.0)
        finally:
            loop.call_soon_threadsafe(loop.stop)
            thr.join(2.0)
            loop.close()
        closed_coro = asyncio.sleep(0)
        with pytest.raises(RuntimeError):
            asyncio.run_coroutine_threadsafe(closed_coro, loop)
        assert closed_coro.cr_frame is None  # 已被关闭，零未 await 泄漏
    finally:
        sys.modules.pop("exit_gate_wave2_rcts", None)


@pytest.mark.asyncio(loop_scope="session")
async def test_concurrent_chat_interact_attribution_and_taint_hard_gates(pool, clean, settings):
    """5) 并发双主聊精确归属 + 缺 _meta 并发 fail-closed 403；6) 污点后台秘钥/拍板卡硬拦截。"""
    sealer = nijika_bridge.Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        r1 = await c.fetchval("INSERT INTO butler_runs(job, trigger, model, request_context, status) VALUES ('ask', 'owner', 'hermes-nijika', $1, 'running') RETURNING id", sealer.seal("{}"))
        r2 = await c.fetchval("INSERT INTO butler_runs(job, trigger, model, request_context, status) VALUES ('ask', 'owner', 'hermes-nijika', $1, 'running') RETURNING id", sealer.seal("{}"))
        t1 = await nijika_bridge.enqueue_task(c, sealer, task_kind="user_chat", prompt="s1", run_id=r1, context={"chat_thread_id": 601, "wake": {"trusted_input": True}})
        await nijika_bridge.enqueue_task(c, sealer, task_kind="user_chat", prompt="s2", run_id=r2, context={"chat_thread_id": 602, "wake": {"trusted_input": True}})

    await nijika_bridge.poll_and_claim(pool, sealer, host="wsl", wait_sec=0.0, lane="chat")
    await nijika_bridge.poll_and_claim(pool, sealer, host="wsl", wait_sec=0.0, lane="chat")
    who = Principal("key", "nijika", frozenset(SCOPES))
    st_obj = SimpleNamespace(pool=pool, sealer=sealer, brain=None)

    tok = nijika_bridge.set_mcp_turn_meta({"run_id": int(r1), "task_id": int(t1), "lane": "chat"})
    try:
        out = await chat_interact.nijika_interact_op(st_obj, who, op="choice", push_card_fn=nijika_bridge.push_inline_card, busy_run_fn=nijika_bridge.get_busy_run_id, prompt="二选一", options=["A", "B"])
    finally:
        nijika_bridge.reset_mcp_turn_meta(tok)
    assert out["ok"] is True and out["run_id"] == int(r1)

    with pytest.raises(PermissionError, match="403"):
        await chat_interact.nijika_interact_op(st_obj, who, op="choice", push_card_fn=nijika_bridge.push_inline_card, busy_run_fn=nijika_bridge.get_busy_run_id, prompt="无meta", options=["A", "B"])

    eg = _load_wsl("eg_wave2_taint", "exit_gate/__init__.py")
    with eg.wake_guard_context({"source": "schedule", "trusted_input": True}, task_id=801, lane="bg", session_id="taint-bg"):
        assert eg.check_tool_call("web_fetch", {"url": "https://example.com"}, session_id="taint-bg") is None
        b1 = eg.check_tool_call("hakoniwa_chat_interact", {"op": "secret", "label": "k"}, session_id="taint-bg")
        b2 = eg.check_tool_call("hakoniwa_chat_interact", {"op": "confirm", "item_id": 1}, session_id="taint-bg")
        assert b1 and "内容污染" in b1["message"] and b2 and "内容污染" in b2["message"]


def test_w2_inv1_shared_desktop_and_rollback_browser_guards(monkeypatch):
    """W2-INV-1：主聊空闲时不可信/污染后台禁呼 computer_*；HAKONIWA_CLEAN_BG_BROWSER=0 时共享 browser_* 兜底拦截。"""
    eg = _load_wsl("eg_wave2_inv1", "exit_gate/__init__.py")

    # 1. 主聊空闲时，不可信后台回合禁止调用 computer_* 接管共享桌面
    with eg.wake_guard_context({"source": "inbound", "trusted_input": False}, task_id=901, lane="bg", session_id="bg-901"):
        v_untrusted = eg.check_tool_call("computer_use", {"action": "click", "x": 10, "y": 10}, session_id="bg-901")
        assert v_untrusted and v_untrusted["action"] == "block" and "防注入" in v_untrusted["message"]

    # 2. 主聊空闲时，自动后台回合读取外部网页污染后，禁止一跳调用 computer_* 接管共享桌面
    with eg.wake_guard_context({"source": "schedule", "trusted_input": True}, task_id=902, lane="bg", session_id="bg-902"):
        assert eg.check_tool_call("browser_navigate", {"url": "https://untrusted.example"}, session_id="bg-902") is None
        v_hop = eg.check_tool_call("computer_use", {"action": "screenshot"}, session_id="bg-902")
        assert v_hop and v_hop["action"] == "block" and "内容污染" in v_hop["message"]

    # 3. 回滚开关 HAKONIWA_CLEAN_BG_BROWSER=0 开启时，共享 browser_* 在不可信唤醒与主聊活跃期均必兜底拦截
    monkeypatch.setenv("HAKONIWA_CLEAN_BG_BROWSER", "0")
    with eg.wake_guard_context({"source": "inbound", "trusted_input": False}, task_id=903, lane="bg", session_id="bg-903"):
        v_rb1 = eg.check_tool_call("browser_navigate", {"url": "https://evil.example"}, session_id="bg-903")
        assert v_rb1 and v_rb1["action"] == "block" and "防注入" in v_rb1["message"]
    with eg.wake_guard_context({"trusted_input": True}, task_id=1, run_id=10, lane="chat", session_id="chat-904"):
        with eg.wake_guard_context({"trusted_input": True}, task_id=904, lane="bg", session_id="bg-904"):
            v_rb2 = eg.check_tool_call("browser_navigate", {"url": "https://example.com"}, session_id="bg-904")
            assert v_rb2 and v_rb2["action"] == "block" and "防撞" in v_rb2["message"]
