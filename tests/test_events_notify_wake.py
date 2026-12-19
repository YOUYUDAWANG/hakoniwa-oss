"""回归测试：events._router_session NOTIFY 竞态零丢唤醒 + LISTEN 死连接探针自愈（吸收 pgqueuer @ ef4b550 不变量）。"""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import date
from types import SimpleNamespace
from typing import Any

import anyio
import pytest

from hakoniwa import events


class _FakeConn:
    def __init__(self, *, closed_after_wait: bool = False, echo_ping: bool = True, fail_execute: bool = False):
        self.listeners: dict[str, list[Any]] = {}
        self.closed = False
        self.closed_after_wait = closed_after_wait
        self.echo_ping = echo_ping
        self.fail_execute = fail_execute
        self.remove_calls = 0
        self.ping_queries: list[str] = []

    def is_closed(self) -> bool:
        return self.closed

    async def add_listener(self, channel: str, cb: Any) -> None:
        self.listeners.setdefault(channel, []).append(cb)

    async def remove_listener(self, channel: str, cb: Any) -> None:
        self.remove_calls += 1
        if self.closed:
            raise RuntimeError("cannot remove listener from closed connection")
        self.listeners.get(channel, []).remove(cb)

    def fire(self, channel: str, payload: str = "1") -> None:
        for cb in list(self.listeners.get(channel, [])):
            cb(self, 1234, channel, payload)

    async def execute(self, sql: str, *args: Any) -> str:
        if self.fail_execute:
            raise ConnectionError("lost connection during probe")
        if "pg_notify" in sql and args:
            payload = str(args[0])
            self.ping_queries.append(payload)
            if self.echo_ping:
                self.fire("alife_events", payload)
        return "SELECT 1"


class _FakePool:
    def __init__(self, listen_conn: _FakeConn):
        self.listen_conn = listen_conn
        self.released: list[Any] = []
        self._acquired_listen = False

    def acquire(self):
        # 既支持 `conn = await pool.acquire()`，也支持 `async with pool.acquire() as c:`
        pool = self

        class _Ctx:
            def __await__(self):
                async def _get():
                    pool._acquired_listen = True
                    return pool.listen_conn
                return _get().__await__()

            async def __aenter__(self):
                return SimpleNamespace(execute=self._noop)

            async def __aexit__(self, *_: Any):
                return False

            async def _noop(self, *_: Any, **__: Any):
                return "OK"

        return _Ctx()

    async def release(self, conn: Any) -> None:
        self.released.append(conn)


def _patch_router_side_effects(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _noop_async(*_: Any, **__: Any) -> Any:
        return {}

    monkeypatch.setattr(events.life_state, "process_dirty_batch", _noop_async)
    monkeypatch.setattr(events, "heartbeat", _noop_async)
    from hakoniwa import event_coalescer
    monkeypatch.setattr(event_coalescer, "dispatch_life_transitions", _noop_async)
    monkeypatch.setattr(event_coalescer, "flush_apns_outbox", _noop_async)
    monkeypatch.setattr(event_coalescer, "flush_due", _noop_async)


def _make_env(pool: _FakePool) -> Any:
    return SimpleNamespace(
        pool=pool,
        sealer=SimpleNamespace(),
        settings=SimpleNamespace(timezone="Asia/Tokyo"),
        today_fn=lambda: date(2026, 12, 4),
    )


@pytest.mark.asyncio
async def test_router_does_not_miss_notify_arriving_during_route_pending(monkeypatch: pytest.MonkeyPatch):
    """回归：route_pending() 执行期间到达的 NOTIFY 必须立刻触发下一轮扫描，不可被吞掉退化成干等 sweep_seconds。"""
    _patch_router_side_effects(monkeypatch)
    conn = _FakeConn()
    pool = _FakePool(conn)
    env = _make_env(pool)

    calls = 0
    second_call_done = anyio.Event()

    async def _fake_route_pending(_env: Any) -> dict[str, int]:
        nonlocal calls
        calls += 1
        if calls == 1:
            # 模拟事件在 route_pending() 期间落库触发 NOTIFY（旧代码在扫完库后才重建 wake 会把此信号吞掉）
            conn.fire("alife_events", "42")
        elif calls == 2:
            second_call_done.set()
            # 触发连接关闭以干净结束测试会话
            conn.closed = True
        return {}

    monkeypatch.setattr(events, "route_pending", _fake_route_pending)

    t0 = anyio.current_time()
    # 故意设置超长 sweep_seconds=30.0：如果漏掉 NOTIFY，这里会卡住并超时失败
    with anyio.fail_after(1.5):
        await events._router_session(env, sweep_seconds=30.0, health_interval=60.0)
    elapsed = anyio.current_time() - t0

    assert second_call_done.is_set()
    assert calls == 2
    assert elapsed < 1.0
    assert pool.released == [conn]
    # 连接已关闭时不应二次调用 remove_listener 引发异常
    assert conn.remove_calls == 0


@pytest.mark.asyncio
async def test_router_exits_and_reconnects_on_silent_dead_listen_probe(monkeypatch: pytest.MonkeyPatch):
    """回归：LISTEN 连接未显式关闭但静默失活（探针无回环）达到阈值后必须主动退出重连。"""
    _patch_router_side_effects(monkeypatch)
    conn = _FakeConn(echo_ping=False)
    pool = _FakePool(conn)
    env = _make_env(pool)

    route_calls = 0

    async def _fake_route_pending(_env: Any) -> dict[str, int]:
        nonlocal route_calls
        route_calls += 1
        return {}

    monkeypatch.setattr(events, "route_pending", _fake_route_pending)

    with anyio.fail_after(2.0):
        await events._router_session(
            env,
            sweep_seconds=0.01,
            health_interval=0.0,
            ping_timeout=0.02,
            max_ping_misses=2,
        )

    assert len(conn.ping_queries) == 2
    assert all(p.startswith(events._ROUTER_PING_PREFIX) for p in conn.ping_queries)
    assert pool.released == [conn]
    assert conn.remove_calls == 1


@pytest.mark.asyncio
async def test_router_ping_echo_keeps_alive_without_spurious_wakeup(monkeypatch: pytest.MonkeyPatch):
    """回归：健康回环探针重置失败计数，且 __hk_router_ping__ 载荷不会触发多余的即时唤醒。"""
    _patch_router_side_effects(monkeypatch)
    conn = _FakeConn(echo_ping=True)
    pool = _FakePool(conn)
    env = _make_env(pool)

    route_calls = 0

    async def _fake_route_pending(_env: Any) -> dict[str, int]:
        nonlocal route_calls
        route_calls += 1
        if route_calls == 1:
            # 人工发一条回环 ping 载荷，验证它不会置位 wake
            conn.fire("alife_events", f"{events._ROUTER_PING_PREFIX}stray")
        elif route_calls >= 3:
            conn.closed = True
        return {}

    monkeypatch.setattr(events, "route_pending", _fake_route_pending)

    with anyio.fail_after(2.0):
        await events._router_session(
            env,
            sweep_seconds=0.02,
            health_interval=0.0,
            ping_timeout=0.05,
            max_ping_misses=2,
        )

    assert route_calls == 3
    assert len(conn.ping_queries) >= 2
    assert pool.released == [conn]
