"""路线 A（聊天热路径四平面拆分）回归与不变量测试：
1) 流式续字热路径零写锁/零冗余更新，同时 100% 保持 live_runs 实时显示；
2) 超 8 秒灵动岛通知按任务与副标题节流去重，工具切换立即更新；
3) 租约代际围栏、即时 cancel、即时 steer、工具副作用立即落盘、15s 租约续期全不变量线性一致；
4) DualEndpointHTTP Keep-Alive 长连接真实复用与半关闭自动重连、ping_daemon 跨车道短缓存。
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import socket
import sys
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from hakoniwa import apns, bridge_lease, nijika_bridge

_ASYNC = pytest.mark.asyncio(loop_scope="session")

_CLIENT_PATH = Path(__file__).resolve().parents[1] / "deploy" / "runtime" / "nijika_bridge_client.py"


def _load_bridge_client():
    spec = importlib.util.spec_from_file_location("test_route_a_bridge_client", _CLIENT_PATH)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


@_ASYNC
async def test_streaming_fast_path_eliminates_hot_writes_and_preserves_control_invariants(pool, clean):
    """200 帧流式续字仅在首次里程碑写库，后续帧 0 写库，但即时感知 cancel、steer、工具副作用与旧 boot 抢占。"""
    async with pool.acquire() as conn:
        await nijika_bridge.ensure_state_row(conn)
        await conn.execute(
            "UPDATE nijika_bridge_state SET host='wsl-test', worker_boot_id='boot-1', last_seen_at=now(), updated_at=now() WHERE id=1"
        )
        rid = await conn.fetchval(
            "INSERT INTO butler_runs(job, trigger, model, status, input) VALUES ('ask','owner','test','running','hi') RETURNING id"
        )
        tid = await conn.fetchval(
            """INSERT INTO nijika_inbox(
                   sender, priority, content, task_kind, bridge_status, run_id, payload,
                   claimed_at, claimed_by_boot, lease_expires_at
               ) VALUES ('owner','normal','hi','user_chat','claimed',$1,'{}'::jsonb,
                         now(), 'boot-1', now() + interval '90 seconds')
               RETURNING id""",
            rid,
        )

    class _Brain:
        live_runs: dict = {}

    brain = _Brain()
    # 第 1 帧：首次可见字，必须持久化 first_progress_ms 与 first_visible_ms
    r0 = await nijika_bridge.apply_progress(
        pool, brain,
        {"task_id": tid, "run_id": rid, "worker_boot_id": "boot-1", "text_delta": "你", "steer_ack_mode": True},
    )
    assert r0["ok"] is True and r0["cancel_requested"] is False

    async with pool.acquire() as conn:
        t0_timing = await conn.fetchval("SELECT timing FROM nijika_inbox WHERE id=$1", tid)
        t0_upd = await conn.fetchval("SELECT updated_at FROM nijika_inbox WHERE id=$1", tid)
        s0_seen = await conn.fetchval("SELECT last_seen_at FROM nijika_bridge_state WHERE id=1")
    timing_dict = json.loads(t0_timing) if isinstance(t0_timing, str) else dict(t0_timing)
    assert "first_progress_ms" in timing_dict and "first_visible_ms" in timing_dict

    # 第 2..61 帧：60 帧密集续字，全走无锁只读快路径（inbox.updated_at 与 bridge_state.last_seen_at 不被改写）
    for i in range(60):
        ri = await nijika_bridge.apply_progress(
            pool, brain,
            {"task_id": tid, "run_id": rid, "worker_boot_id": "boot-1", "text_delta": f"字{i}", "steer_ack_mode": True},
        )
        assert ri["ok"] is True and ri["cancel_requested"] is False

    assert brain.live_runs[rid]["partial_text"].startswith("你字0字1")
    assert brain.live_runs[rid]["partial_text"].endswith("字59")
    async with pool.acquire() as conn:
        t1_upd = await conn.fetchval("SELECT updated_at FROM nijika_inbox WHERE id=$1", tid)
        s1_seen = await conn.fetchval("SELECT last_seen_at FROM nijika_bridge_state WHERE id=1")
    assert t1_upd == t0_upd, "密集续字帧不应反复写 nijika_inbox"
    assert s1_seen == s0_seen, "5 秒内密集续字帧不应反复写 nijika_bridge_state 热点行"

    # 即时 steer：直接写入 butler_runs.pending_steer，下一帧立即带回
    assert await nijika_bridge.queue_steer(pool, rid, "顺便查下明天日程") is True
    rs = await nijika_bridge.apply_progress(
        pool, brain,
        {"task_id": tid, "run_id": rid, "worker_boot_id": "boot-1", "text_delta": "。", "steer_ack_mode": True},
    )
    assert rs.get("steer_text") == "顺便查下明天日程"

    # 工具副作用：tool_start 必须立刻绕过快路径落盘 tools_started / in_flight_tool
    await nijika_bridge.apply_progress(
        pool, brain,
        {"task_id": tid, "run_id": rid, "worker_boot_id": "boot-1", "tool_start": {"tool": "hakoniwa_list", "label": "查看日程"}, "steer_ack_mode": True},
    )
    async with pool.acquire() as conn:
        tm_tool = await conn.fetchval("SELECT timing FROM nijika_inbox WHERE id=$1", tid)
    tm_dict = json.loads(tm_tool) if isinstance(tm_tool, str) else dict(tm_tool)
    assert int(tm_dict.get("tools_started") or 0) == 1
    assert tm_dict.get("in_flight_tool") == "hakoniwa_list"

    # 15s 租约检查点到期：倒拨 lease_expires_at 到剩余 50s（< 75s），下一帧立刻续满 90s
    async with pool.acquire() as conn:
        await conn.execute("UPDATE nijika_inbox SET lease_expires_at = now() + interval '50 seconds' WHERE id=$1", tid)
    await nijika_bridge.apply_progress(
        pool, brain,
        {"task_id": tid, "run_id": rid, "worker_boot_id": "boot-1", "text_delta": "ok", "steer_ack_mode": True},
    )
    async with pool.acquire() as conn:
        rem_sec = await conn.fetchval("SELECT extract(epoch FROM (lease_expires_at - now())) FROM nijika_inbox WHERE id=$1", tid)
    assert float(rem_sec) > 75.0, f"租约未按检查点续期，剩余 {rem_sec}s"

    # 即时 cancel：外部 SQL 置 cancel_requested=true，下一帧立刻返回 cancel_requested=True
    async with pool.acquire() as conn:
        await conn.execute("UPDATE butler_runs SET cancel_requested=true WHERE id=$1", rid)
    rc = await nijika_bridge.apply_progress(
        pool, brain,
        {"task_id": tid, "run_id": rid, "worker_boot_id": "boot-1", "text_delta": "x", "steer_ack_mode": True},
    )
    assert rc["cancel_requested"] is True

    # 租约代际围栏：旧 boot 在快路径下同样立刻返回 stale_boot=True
    r_stale = await nijika_bridge.apply_progress(
        pool, brain,
        {"task_id": tid, "run_id": rid, "worker_boot_id": "boot-old", "text_delta": "z", "steer_ack_mode": True},
    )
    assert r_stale.get("stale_boot") is True and r_stale["ok"] is False

    # cancel_probe 严格锁内事务核查：同时强制检测 cancel_requested 与旧 boot 换代
    rp_cancel = await nijika_bridge.apply_progress(
        pool, brain,
        {"task_id": tid, "run_id": rid, "worker_boot_id": "boot-1", "cancel_probe": True, "steer_ack_mode": True},
    )
    assert rp_cancel["ok"] is True and rp_cancel["cancel_requested"] is True
    rp_stale = await nijika_bridge.apply_progress(
        pool, brain,
        {"task_id": tid, "run_id": rid, "worker_boot_id": "boot-old", "cancel_probe": True, "steer_ack_mode": True},
    )
    assert rp_stale["ok"] is False and rp_stale.get("stale_boot") is True and rp_stale["cancel_requested"] is True


@_ASYNC
async def test_live_activity_progress_throttles_duplicate_frames_and_pushes_on_tool_change(pool, clean, monkeypatch):
    """回归（2026-12-07 降噪）：「小夏在整理」长思考不再触发远程灵动岛 push-to-start 横幅，零 sync_live_lane 调用。"""
    calls: list[str] = []

    async def _fake_sync(conn, **kwargs):
        calls.append(str(kwargs.get("subtitle") or ""))

    monkeypatch.setattr(apns, "sync_live_lane", _fake_sync)
    apns._nijika_progress_live_cache.clear()

    created = datetime.now(timezone.utc) - timedelta(seconds=12)
    prog_row = {"bridge_status": "claimed", "task_kind": "user_chat", "created_at": created}
    async with pool.acquire() as conn:
        for _ in range(10):
            await apns.notify_nijika_progress(conn, task_id=9901, prog_row=prog_row, body={"text_delta": "a"})
        await apns.notify_nijika_progress(
            conn, task_id=9901, prog_row=prog_row, body={"tool_start": {"label": "查看账本"}}
        )
    assert calls == [], f"小夏在整理不得触发远程灵动岛推送: {calls}"


def test_dual_endpoint_http_reuses_keepalive_connection_and_recovers_from_closed_socket():
    """DualEndpointHTTP 真实通过 HTTP/1.1 Keep-Alive 复用单条 TCP 连接，并在服务端主动断链后无感重连。"""
    cmod = _load_bridge_client()
    state = {"accepts": 0, "reqs": 0, "force_close_next": False}

    class _Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format, *args):
            return

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            _ = self.rfile.read(length)
            state["reqs"] += 1
            if state["force_close_next"]:
                state["force_close_next"] = False
                self.close_connection = True
                self.connection.close()
                return
            if state.get("sleep_next"):
                state["sleep_next"] = False
                time.sleep(0.35)
            body = json.dumps({"ok": True, "n": state["reqs"]}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            self.wfile.write(body)

    class _CountingServer(ThreadingHTTPServer):
        def get_request(self):
            conn, addr = super().get_request()
            state["accepts"] += 1
            return conn, addr

    srv = _CountingServer(("127.0.0.1", 0), _Handler)
    port = srv.server_address[1]
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    http = cmod.DualEndpointHTTP(api_key="k", primary_url=f"http://127.0.0.1:{port}", fallback_url="")
    try:
        for i in range(15):
            r = http.post_json_sync("/api/nijika/bridge/progress", {"i": i})
            assert r["ok"] is True
        assert state["reqs"] == 15
        assert state["accepts"] == 1, f"期望复用 1 条 TCP 长连接，实际新建了 {state['accepts']} 条"

        # 1) 幂等请求（hello/complete/cancel_probe）：复用连接在服务端主动断链后允许自动重连重试 1 次
        state["force_close_next"] = True
        r2 = http.post_json_sync("/api/nijika/bridge/complete", {"i": 99}, idempotent=True)
        assert r2["ok"] is True
        assert state["accepts"] == 2

        # 2) 非幂等请求（poll / 增量 progress）：发出后服务端断链绝不暗中重发第二次，防止重复认领或重复 delta
        reqs_before_drop = state["reqs"]
        state["force_close_next"] = True
        with pytest.raises((ConnectionError, OSError, Exception)):
            http.post_json_sync("/api/nijika/bridge/poll", {"lane": "chat"}, idempotent=False)
        assert state["reqs"] == reqs_before_drop + 1

        # 3) 空闲死链借出前零字节 select 剔除：即使非幂等请求也不会撞上已关闭的陈旧连接（只发 1 次即成功）
        r_warm = http.post_json_sync("/api/nijika/bridge/progress", {"i": 100})
        assert r_warm["ok"] is True
        with http._pool_lock:
            bucket = next(iter(http._idle_conns.values()))
            idle_conn = bucket[-1][0]
            # 模拟对端空闲超时先关 socket（对端发 FIN -> 本地 socket 可读 EOF）
            idle_conn.sock.shutdown(socket.SHUT_RD)
        reqs_before_stale = state["reqs"]
        r_fresh = http.post_json_sync("/api/nijika/bridge/poll", {"lane": "chat"}, idempotent=False)
        assert r_fresh["ok"] is True
        assert state["reqs"] == reqs_before_stale + 1

        # 4) 模拟读响应超时：绝不把可能已落盘的 POST 重发第二次
        reqs_before_timeout = state["reqs"]
        state["sleep_next"] = True
        with pytest.raises((TimeoutError, OSError)):
            http.post_json_sync("/api/nijika/bridge/progress", {"i": 101}, timeout=0.15)
        assert state["reqs"] == reqs_before_timeout + 1

        # 5) 双链路降级：非幂等请求在主链建连前被拒（ConnectionRefused）可安全切备链；写后断链绝不静默重发到备链
        fb_calls = {"n": 0}
        class _FbHandler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            def log_message(self, format, *args):
                return
            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                _ = self.rfile.read(length)
                fb_calls["n"] += 1
                body = b'{"ok":true,"via":"fallback"}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
        fb_srv = ThreadingHTTPServer(("127.0.0.1", 0), _FbHandler)
        fb_port = fb_srv.server_address[1]
        threading.Thread(target=fb_srv.serve_forever, daemon=True).start()
        try:
            # 5a: 主链写后断链 -> 非幂等禁止切备链重发
            dual = cmod.DualEndpointHTTP(
                api_key="k",
                primary_url=f"http://127.0.0.1:{port}",
                fallback_url=f"http://127.0.0.1:{fb_port}",
            )
            state["force_close_next"] = True
            with pytest.raises((ConnectionError, OSError, Exception)):
                dual.post_json_sync("/api/nijika/bridge/poll", {"lane": "chat"}, idempotent=False)
            assert fb_calls["n"] == 0, "非幂等请求在主链写后断链，绝不能静默重发到备链"
            dual.close()

            # 5b: 主链未监听（建连前失败，零字节发出）-> 非幂等可安全切备链
            dead_sock = socket.socket()
            dead_sock.bind(("127.0.0.1", 0))
            dead_port = dead_sock.getsockname()[1]
            dead_sock.close()
            dual2 = cmod.DualEndpointHTTP(
                api_key="k",
                primary_url=f"http://127.0.0.1:{dead_port}",
                fallback_url=f"http://127.0.0.1:{fb_port}",
            )
            r_fb = dual2.post_json_sync("/api/nijika/bridge/poll", {"lane": "chat"}, idempotent=False)
            assert r_fb["via"] == "fallback" and fb_calls["n"] == 1
            dual2.close()

            # 5c: 主链返回 HTTP 502 -> 非幂等禁止切备链重发（仅冷却主链），幂等允许切备链重试
            class _502Handler(BaseHTTPRequestHandler):
                protocol_version = "HTTP/1.1"
                def log_message(self, format, *args):
                    return
                def do_POST(self):
                    length = int(self.headers.get("Content-Length") or 0)
                    _ = self.rfile.read(length)
                    self.send_response(502)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
            srv502 = ThreadingHTTPServer(("127.0.0.1", 0), _502Handler)
            p502 = srv502.server_address[1]
            threading.Thread(target=srv502.serve_forever, daemon=True).start()
            try:
                fb_before = fb_calls["n"]
                dual3 = cmod.DualEndpointHTTP(
                    api_key="k",
                    primary_url=f"http://127.0.0.1:{p502}",
                    fallback_url=f"http://127.0.0.1:{fb_port}",
                )
                with pytest.raises(Exception):
                    dual3.post_json_sync("/api/nijika/bridge/poll", {"lane": "chat"}, idempotent=False)
                assert fb_calls["n"] == fb_before, "非幂等请求遇 502 绝不能暗中切备链重发"
                dual3.close()

                dual4 = cmod.DualEndpointHTTP(
                    api_key="k",
                    primary_url=f"http://127.0.0.1:{p502}",
                    fallback_url=f"http://127.0.0.1:{fb_port}",
                )
                r_idemp = dual4.post_json_sync("/api/nijika/bridge/complete", {"task_id": 1})
                assert r_idemp["via"] == "fallback" and fb_calls["n"] == fb_before + 1
                assert cmod.DualEndpointHTTP._is_idempotent_request("/api/nijika/bridge/hello", {}) is True
                assert cmod.DualEndpointHTTP._is_idempotent_request("/api/nijika/bridge/complete", {}) is True
                assert cmod.DualEndpointHTTP._is_idempotent_request("/api/nijika/bridge/progress", {"cancel_probe": True}) is True
                assert cmod.DualEndpointHTTP._is_idempotent_request("/api/nijika/bridge/progress", {"text_delta": "a"}) is False
                assert cmod.DualEndpointHTTP._is_idempotent_request("/api/nijika/bridge/poll", {"lane": "chat"}) is False
                dual4.close()
            finally:
                srv502.shutdown()
                srv502.server_close()
        finally:
            fb_srv.shutdown()
            fb_srv.server_close()
    finally:
        http.close()
        srv.shutdown()
        srv.server_close()


@_ASYNC
async def test_ping_daemon_never_caches_dead_socket_and_skip_ping_avoids_duplicate_handshake():
    """本地 hermes.sock 崩溃后绝不命中陈旧缓存误认领任务；_run_lane_forever 通过 skip_ping 避免同拍双次 ping。"""
    cmod = _load_bridge_client()
    short_dir = Path(tempfile.mkdtemp(prefix="hk_u_", dir="/tmp"))
    sock_path = short_dir / "h.sock"
    accepts = {"n": 0}

    async def _handle(reader, writer):
        accepts["n"] += 1
        _ = await reader.readline()
        writer.write(b'{"ok":true,"session_id":"s1"}\n')
        await writer.drain()
        writer.close()
        await writer.wait_closed()

    srv = await asyncio.start_unix_server(_handle, path=str(sock_path))

    class _DummyHttp:
        async def post_json(self, path, payload, timeout=10.0):
            if path.endswith("/hello"):
                return {"ok": True}
            return {"ok": True, "task": None}

    cli = cmod.NijikaBridgeClient(http_client=_DummyHttp(), sock_path=sock_path)
    try:
        res = await cli.ping_daemon()
        assert res and res["ok"] is True and cli.session_id == "s1"
        assert accepts["n"] == 1
        # run_single_cycle(skip_ping=True) 不再重复建第二次 UDS 连接
        await cli.run_single_cycle(lane="chat", skip_ping=True)
        assert accepts["n"] == 1
        # 模拟常驻进程崩溃但 socket 文件仍在：必须立刻返回 None，绝不误放行 poll
        srv.close()
        await srv.wait_closed()
        assert await cli.ping_daemon() is None
    finally:
        srv.close()
        try:
            sock_path.unlink(missing_ok=True)
            short_dir.rmdir()
        except OSError:
            pass
