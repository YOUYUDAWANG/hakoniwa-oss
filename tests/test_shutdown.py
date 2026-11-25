"""停服务不被长连接拖住（2026-11-08 回归）：

uvicorn 默认会一直等还开着的连接自己断。网页的实时流、MCP 的流永远不会自己断，
于是每次部署重启都卡满 systemd 的 90 秒、被 SIGKILL。这里开一条永不结束的流，再让服务器退出，
它必须在宽限期过后自己收尾退出。"""

import asyncio
import socket
import threading
import time
import types

import httpx
import pytest
import uvicorn
from starlette.applications import Starlette
from starlette.responses import StreamingResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from hakoniwa import server
from hakoniwa.config import Settings


async def _forever(request):
    async def gen():
        while True:
            yield b"data: ping\n\n"
            await asyncio.sleep(0.1)
    return StreamingResponse(gen(), media_type="text/event-stream")


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def test_default_config_has_shutdown_grace():
    cfg = server.uvicorn_config(Starlette(), Settings())
    assert cfg.timeout_graceful_shutdown == server.SHUTDOWN_GRACE_SECONDS
    assert 0 < server.SHUTDOWN_GRACE_SECONDS < 30   # 要比 systemd 的 TimeoutStopSec 短


async def test_shutdown_does_not_wait_forever_for_open_stream():
    port = _free_port()
    s = Settings(host="127.0.0.1", port=port)
    srv = uvicorn.Server(server.uvicorn_config(Starlette(routes=[Route("/stream", _forever)]), s, grace=1))
    task = asyncio.create_task(srv.serve())
    try:
        for _ in range(100):
            if srv.started:
                break
            await asyncio.sleep(0.05)
        assert srv.started
        async with httpx.AsyncClient(timeout=5) as client:
            async with client.stream("GET", f"http://127.0.0.1:{port}/stream") as resp:
                assert resp.status_code == 200
                chunks = resp.aiter_bytes()   # 要留住迭代器：临时的会被回收、顺手把连接关掉，就测不出卡住了
                await chunks.__anext__()      # 流已经在推了
                t0 = time.monotonic()
                srv.should_exit = True
                await asyncio.wait_for(asyncio.shield(task), timeout=8)
                assert time.monotonic() - t0 < 5
    finally:
        if not task.done():
            srv.force_exit = True
            task.cancel()


@pytest.mark.asyncio(loop_scope="session")
async def test_events_stream_ends_promptly_when_server_stops(pool, clean, settings, monkeypatch):
    """回归（2026-11-09）：网页开着实时流时，每次部署重启都要等满宽限期（10 秒）才停，期间网页打不开。
    服务一进入停止状态，实时流就要自己收尾，不等保活周期、不等被强断。"""
    from fakes import FakeNenrin
    fake = FakeNenrin()
    real_n = server.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real_n(s, transport=httpx.MockTransport(fake.handler)))
    monkeypatch.setattr(server, "STREAM_PING", 0.5)   # 保活勤一点：没修好时也能按时读到下一行、判失败，不会挂死
    monkeypatch.setattr(server, "STOP_POLL", 0.1)
    stopper = types.SimpleNamespace(should_exit=False)
    monkeypatch.setattr(server, "_SERVER", stopper)
    s = settings.model_copy(update={"dev_owner": True})
    with TestClient(server.build_app(s), client=("127.0.0.1", 5000)) as tc:
        timer = threading.Timer(0.4, lambda: setattr(stopper, "should_exit", True))
        timer.start()
        t0 = time.monotonic()
        ended = False
        with tc.stream("GET", "/api/events/stream") as r:
            assert r.status_code == 200
            lines = []
            for line in r.iter_lines():
                lines.append(line)
                if time.monotonic() - t0 > 3:
                    break
            else:
                ended = True
        timer.join()
        assert lines and lines[0] == "event: ready"
        assert ended and time.monotonic() - t0 < 3, "停服务时实时流应在半秒级自己收尾"


async def test_stop_aware_receive_reports_disconnect_when_server_stops(monkeypatch):
    """回归（2026-11-09）：MCP 客户端挂着的长连接停服务时不会自己断，每次部署拖满 10 秒宽限期被强断。
    stop_aware_receive 在服务进入停止状态时返回 http.disconnect，挂着等客户端消息的流见到就收尾。"""
    stopper = types.SimpleNamespace(should_exit=False)
    monkeypatch.setattr(server, "_SERVER", stopper)
    never = asyncio.Event()

    async def receive():
        await never.wait()
        return {"type": "http.request", "body": b""}

    wrapped = server.stop_aware_receive(receive, poll=0.05)
    asyncio.get_running_loop().call_later(0.2, lambda: setattr(stopper, "should_exit", True))
    t0 = time.monotonic()
    msg = await asyncio.wait_for(wrapped(), timeout=3)
    assert msg == {"type": "http.disconnect"} and time.monotonic() - t0 < 1

    async def ready():
        return {"type": "http.request", "body": b"x"}
    stopper.should_exit = False
    assert await server.stop_aware_receive(ready, poll=0.05)() == {"type": "http.request", "body": b"x"}


async def test_run_until_stopping_ends_streams_that_never_read_receive(monkeypatch):
    """回归（2026-11-09）：新版 MCP 库的 GET 长连接不读 receive()，只等内部内存流；注入 http.disconnect 没用，
    每次部署都被 uvicorn 等满宽限期再强取消，日志一次十几个 CancelledError。停服务时要主动结束并补上响应结尾。"""
    stopper = types.SimpleNamespace(should_exit=False)
    monkeypatch.setattr(server, "_SERVER", stopper)
    never = asyncio.Event()

    async def stream_app(scope, receive, send):   # 只往外推，从不读 receive
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"data: hi\n\n", "more_body": True})
        await never.wait()

    async def receive():
        await never.wait()
        return {"type": "http.disconnect"}

    sent = []

    async def send(msg):
        sent.append(msg)

    asyncio.get_running_loop().call_later(0.2, lambda: setattr(stopper, "should_exit", True))
    t0 = time.monotonic()
    await asyncio.wait_for(server.run_until_stopping(stream_app, {"type": "http"}, receive, send, poll=0.05), timeout=3)
    assert time.monotonic() - t0 < 1
    assert sent[-1] == {"type": "http.response.body", "body": b"", "more_body": False}, "要补上响应结尾，不能让连接半截挂着"

    # 没停服务：普通请求原样跑完，不多发东西
    stopper.should_exit = False
    sent.clear()

    async def quick_app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})
    await server.run_until_stopping(quick_app, {"type": "http"}, receive, send, poll=0.05)
    assert [m["type"] for m in sent] == ["http.response.start", "http.response.body"]


@pytest.mark.asyncio(loop_scope="session")
async def test_space_stream_ends_promptly_when_server_stops(pool, clean, settings, monkeypatch):
    """回归（2026-11-15）：新空间的实时流 /api/space/stream 一等 15 秒、不看服务在不在停。
    每个开着的新空间页面都把部署重启拖满 10 秒宽限期，一天重启 77 次、每次约 11 秒公网 502。
    服务一进入停止状态，它要和 /api/events/stream 一样半秒级自己收尾。"""
    from fakes import FakeNenrin
    from hakoniwa import living_desk
    fake = FakeNenrin()
    real_n = server.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real_n(s, transport=httpx.MockTransport(fake.handler)))
    monkeypatch.setattr(living_desk, "SPACE_STREAM_PING", 0.5)   # 没修好时也能按时读到保活行、判失败，不会挂死
    monkeypatch.setattr(server, "STOP_POLL", 0.1)
    stopper = types.SimpleNamespace(should_exit=False)
    monkeypatch.setattr(server, "_SERVER", stopper)
    s = settings.model_copy(update={"dev_owner": True})
    with TestClient(server.build_app(s), client=("127.0.0.1", 5000)) as tc:
        timer = threading.Timer(0.4, lambda: setattr(stopper, "should_exit", True))
        timer.start()
        t0 = time.monotonic()
        ended = False
        with tc.stream("GET", "/api/space/stream") as r:
            assert r.status_code == 200
            lines = []
            for line in r.iter_lines():
                lines.append(line)
                if time.monotonic() - t0 > 3:
                    break
            else:
                ended = True
        timer.join()
        assert any(l.startswith("event: desk_patch") for l in lines)
        assert ended and time.monotonic() - t0 < 3, "停服务时新空间实时流应在半秒级自己收尾"


@pytest.mark.asyncio(loop_scope="session")
async def test_space_stream_keeps_pushing_until_server_stops(pool, clean, settings, monkeypatch):
    """停机收尾不能把正常推送弄断：服务还在时，后来发生的台面事件要送到；一进入停止就自己收尾。
    只留这条测试、把等待循环改回不看 server_stopping，这里会在 3 秒内读不到结束。"""
    from fakes import FakeNenrin
    from hakoniwa import living_desk, streams
    fake = FakeNenrin()
    real_n = server.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real_n(s, transport=httpx.MockTransport(fake.handler)))
    monkeypatch.setattr(living_desk, "SPACE_STREAM_PING", 0.4)
    monkeypatch.setattr(server, "STOP_POLL", 0.1)
    stopper = types.SimpleNamespace(should_exit=False)
    monkeypatch.setattr(server, "_SERVER", stopper)
    s = settings.model_copy(update={"dev_owner": True})
    subscribed = threading.Event()

    def push_then_stop():
        if not subscribed.wait(3):
            return
        time.sleep(0.2)  # 等首包交出去、流已经挂上订阅，再推，避免事件落在订阅前
        streams.publish_space_event("cartridge_patch", {"cartridge": "zine"})
        time.sleep(0.3)
        stopper.should_exit = True

    threading.Thread(target=push_then_stop, daemon=True).start()
    with TestClient(server.build_app(s), client=("127.0.0.1", 5000)) as tc:
        t0 = time.monotonic()
        ended = False
        with tc.stream("GET", "/api/space/stream") as r:
            assert r.status_code == 200
            lines = []
            for line in r.iter_lines():
                lines.append(line)
                if line.startswith("event: desk_patch"):
                    subscribed.set()
                if time.monotonic() - t0 > 3:
                    break
            else:
                ended = True
        assert any(l.startswith("event: desk_patch") for l in lines)
        assert any(l.startswith("event: cartridge_patch") for l in lines), "没停服务时，新的空间事件要推下来"
        assert ended and time.monotonic() - t0 < 3, "停服务时新空间实时流应在半秒级自己收尾"


async def test_bridge_long_poll_returns_promptly_when_server_stops(monkeypatch):
    """回归（2026-11-15）：家里 agent_host_15 的助手桥接长轮询 cloud_server 领任务，等满才回；每次部署重启都被这两条连接拖满 10 秒宽限期再强断。"""
    from hakoniwa import nijika_bridge
    stopper = types.SimpleNamespace(should_exit=False)
    monkeypatch.setattr(server, "_SERVER", stopper)
    monkeypatch.setattr(server, "STOP_POLL", 0.05)
    asyncio.get_running_loop().call_later(0.2, lambda: setattr(stopper, "should_exit", True))
    t0 = time.monotonic()
    woke = await asyncio.wait_for(nijika_bridge.wait_for_inbox_wakeup(25), timeout=5)
    assert woke is False and time.monotonic() - t0 < 1
    stopper.should_exit = False   # 平时：被叫醒照常马上回 True
    asyncio.get_running_loop().call_later(0.1, nijika_bridge.notify_inbox_wakeup)
    assert await asyncio.wait_for(nijika_bridge.wait_for_inbox_wakeup(25), timeout=5) is True
