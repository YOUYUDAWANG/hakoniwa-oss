"""虹夏常驻进程压缩主会话：写不出摘要就不压，换替补模型再写（2026-11-16 问题 #101）。

当天 08:50 重启时，压缩用的 carbon-low 额度冷却，Hermes 退成 deterministic_fallback，丢掉 49 条旧消息没留摘要。
这里用假的 Hermes 压缩接口：开着 abort_on_summary_failure 时写不出摘要就整次作废；没开时照旧退成直接丢消息。"""

from __future__ import annotations

import contextlib
import contextvars
import importlib.util
import sys
import types
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]

_PIN: contextvars.ContextVar = contextvars.ContextVar("pin", default=None)


@dataclass
class _Result:
    status: str
    before_messages: list
    after_messages: list
    before_tokens: int
    after_tokens: int
    request: Any = None
    summary: Any = None


@dataclass
class _Hermes:
    """假的 Hermes：broken 里的模型写摘要会失败（额度冷却）。"""
    broken: set = field(default_factory=set)
    calls: list = field(default_factory=list)
    finalized: list = field(default_factory=list)

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        manual = types.ModuleType("agent.conversation_compression_manual")
        manual.MIN_MESSAGES = 4
        manual.estimate_request_tokens = lambda agent, msgs: 1000 * len(msgs)
        manual.parse_compress_args = lambda raw: raw
        manual.compress_now = self.compress_now
        conv = types.ModuleType("agent.conversation_compression")
        conv.finalize_context_engine_compression_notification = lambda agent, committed: self.finalized.append(committed)
        comp = types.ModuleType("agent.context_compressor")

        @contextlib.contextmanager
        def pin_summary_route(route):
            token = _PIN.set(route)
            try:
                yield
            finally:
                _PIN.reset(token)

        comp.pin_summary_route = pin_summary_route
        pkg = types.ModuleType("agent")
        for name, mod in (("agent", pkg), ("agent.conversation_compression_manual", manual),
                          ("agent.conversation_compression", conv), ("agent.context_compressor", comp)):
            monkeypatch.setitem(sys.modules, name, mod)

    def compress_now(self, agent, history, req, task_id="default"):
        route = _PIN.get()
        model = (route or {}).get("model") or agent.model
        self.calls.append({"model": model, "route": route, "abort": agent.context_compressor.abort_on_summary_failure})
        before = list(history)
        if model in self.broken:
            if agent.context_compressor.abort_on_summary_failure:
                agent.context_compressor._last_compress_aborted = True
                return _Result("compressed", before, before, len(before) * 1000, len(before) * 1000)
            agent.context_compressor._last_summary_fallback_used = True      # 旧行为：丢掉中间的，不留摘要
            kept = before[:1] + before[-2:]
            return _Result("compressed", before, kept, len(before) * 1000, len(kept) * 1000)
        summary = {"role": "user", "content": f"[摘要 by {model}]"}
        after = before[:1] + [summary] + before[-2:]
        return _Result("compressed", before, after, len(before) * 1000, len(after) * 1000)


def _daemon():
    spec = importlib.util.spec_from_file_location("nijika_hermes_daemon_compaction", ROOT / "deploy" / "runtime" / "nijika_hermes_daemon.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _agent():
    compressor = SimpleNamespace(abort_on_summary_failure=False, _clear_compression_failure_cooldown=lambda: None)
    return SimpleNamespace(model="studio/gemini-4-carbon(low)", provider="custom", base_url="https://gw.test/v1",
                           api_key="k", api_mode="chat_completions", session_id="s1", context_compressor=compressor)


def _history(n: int = 20) -> list[dict]:
    return [{"role": "user" if i % 2 == 0 else "assistant", "content": f"第 {i} 句"} for i in range(n)]


def test_main_model_cooling_falls_back_to_next_model_instead_of_dropping(monkeypatch, tmp_path):
    d = _daemon()
    hermes = _Hermes(broken={"studio/gemini-4-carbon(low)"})
    hermes.install(monkeypatch)
    agent, history = _agent(), _history()
    sid, after, info = d.compact_agent_history(
        agent=agent, history=history, current_sid="s1", main_session_file=tmp_path / "main.json",
        summary_models=["studio/gemini-4-carbon(low)", "grok-4.7"])
    assert info["status"] == "compressed" and info["summary_model"] == "grok-4.7"
    assert info["tried"] == [{"model": "studio/gemini-4-carbon(low)", "result": "summary_failed"}]
    assert any(m["content"] == "[摘要 by grok-4.7]" for m in after)
    assert [c["abort"] for c in hermes.calls] == [True, True]                # 每次都开着「写不出就作废」
    assert hermes.calls[0]["route"] is None and hermes.calls[1]["route"]["model"] == "grok-4.7"
    assert hermes.calls[1]["route"]["base_url"] == "https://gw.test/v1"
    assert hermes.finalized == [False, True]
    assert agent.context_compressor.abort_on_summary_failure is False          # 用完还原


def test_every_model_failing_keeps_the_session_untouched(monkeypatch, tmp_path):
    d = _daemon()
    hermes = _Hermes(broken={"studio/gemini-4-carbon(low)", "grok-4.7"})
    hermes.install(monkeypatch)
    agent, history = _agent(), _history()
    sid, after, info = d.compact_agent_history(
        agent=agent, history=history, current_sid="s1", main_session_file=tmp_path / "main.json",
        summary_models=["studio/gemini-4-carbon(low)", "grok-4.7"])
    assert info["status"] == "aborted" and sid == "s1"
    assert after == history and len(after) == 20                              # 一条都没丢
    assert hermes.finalized == [False, False]


def test_default_still_refuses_to_drop_with_only_the_main_model(monkeypatch, tmp_path):
    """没给替补（外部发 compact 命令的老调用方式）也不许退成直接丢消息。"""
    d = _daemon()
    _Hermes(broken={"studio/gemini-4-carbon(low)"}).install(monkeypatch)
    history = _history()
    _, after, info = d.compact_agent_history(agent=_agent(), history=history, current_sid="s1",
                                             main_session_file=tmp_path / "main.json")
    assert info["status"] == "aborted" and after == history


def test_summary_model_order_puts_cooling_models_last():
    d = _daemon()
    health = d.ModelHealth(None, fallbacks={"a": ("b", "c")}, clock=lambda: 100.0)
    health.cool_until["a"] = 200.0
    assert d.summary_models_for(health, "a") == ["b", "c", "a"]
    assert d.summary_models_for(None, "a") == ["a"]


@pytest.mark.asyncio
async def test_core_mcp_recovers_parked_servers_and_a_missing_talker_tool(monkeypatch):
    import asyncio

    blocks = _daemon()._tb
    clock = [100.0]
    monkeypatch.setattr(blocks, "monotonic", lambda: clock[0])
    mcp_tool = SimpleNamespace(_PARKED_RETRY_INTERVAL=300)
    blocks.shorten_core_mcp_retry(mcp_tool)
    assert mcp_tool._PARKED_RETRY_INTERVAL == 20
    blocks.shorten_core_mcp_retry(SimpleNamespace())

    tool = {"function": {"name": "mcp__alife__hakoniwa_subconscious"}}
    terminal = {"function": {"name": "terminal"}}
    main, bg, sub = (SimpleNamespace(tools=[]) for _ in range(3))
    side = blocks.ChatConversation("side")
    side.agent = SimpleNamespace(tools=[])
    connected = False
    calls = []

    def status():
        return [{"name": name, "connected": connected} for name in ("alife", "nenrin")]

    def reload_agents(talker, *others):
        nonlocal connected
        calls.append((talker, *others))
        talker.tools = [tool]
        for worker in others:
            worker.tools = [tool] if worker is side.agent else [tool, terminal]
        connected = True
        return {"servers": status()}

    daemon = SimpleNamespace(
        agent=main, bg_agent=bg, subconscious_agent=sub, reload_mcp_fn=reload_agents,
        _chat_lock=asyncio.Lock(), _bg_lock=asyncio.Lock(), _subconscious_lock=asyncio.Lock(),
        conversations={"side": side},
    )
    recovery = blocks.CoreMCPRecovery(status)
    await asyncio.gather(recovery.ensure_core_mcp_ready(daemon), recovery.ensure_core_mcp_ready(daemon))
    assert calls == [(main, bg, sub, side.agent)]
    assert connected and main.tools == side.agent.tools == [tool]
    assert bg.tools == sub.tools == [tool, terminal]

    main.tools.clear()
    clock[0] += 10
    await recovery.ensure_core_mcp_ready(daemon)
    assert len(calls) == 1
    clock[0] += 6
    await recovery.ensure_core_mcp_ready(daemon)
    assert len(calls) == 2 and main.tools == [tool]
    # Phase B (P0-01): 仅 hakoniwa_task 在主聊工具表（旧 hakoniwa_subconscious 处于 deferred）时，绝不触发误 reload
    main.tools = [{"function": {"name": "mcp__alife__hakoniwa_task"}}]
    clock[0] += 30
    await recovery.ensure_core_mcp_ready(daemon)
    assert len(calls) == 2
    await blocks.CoreMCPRecovery().ensure_core_mcp_ready(daemon)
    assert len(calls) == 2


def test_chat_preparation_keeps_existing_work_and_is_per_engine(monkeypatch):
    import sys
    class Engine:
        prepared_compaction = None

    monkeypatch.setitem(sys.modules, "agent.context_compressor", SimpleNamespace(ContextCompressor=Engine))
    released = []
    monkeypatch.setitem(sys.modules, "agent.prepared_compaction", SimpleNamespace(PreparedCompaction=object, release_for_agent=released.append))
    prepare = _daemon()._tb.prepare_chat_compaction
    first, second = [SimpleNamespace(context_compressor=Engine()) for _ in range(2)]
    prepare(first)
    held = first.context_compressor.prepared_compaction
    prepare(first)
    prepare(second, previous=first)
    assert released == [first]
    assert first.context_compressor.prepared_compaction is held
    assert second.context_compressor.prepared_compaction is not held
    prepare(SimpleNamespace(context_compressor=object()))
