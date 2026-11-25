"""ActivityWatch 端侧感知采集器单测：
1. 真实结构事件脱敏硬保证：窗口标题 title 和 URL 绝不上报，前台应用与专注时长聚合准确；
2. ActivityWatch 端口关闭或超时（>2.0s）时静默降级、不抛出未捕获异常；
3. 同一小时窗口二次运行幂等不重复上报；
4. hakoniwa-collector.py 别名可正常导入并调用。
"""
from __future__ import annotations

import importlib.util
import json
import socket
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import urlparse

import pytest

DEPLOY_MAC = Path(__file__).resolve().parent.parent / "deploy" / "mac"


def _load_collector(name: str = "alife_collector"):
    spec = importlib.util.spec_from_file_location(name, str(DEPLOY_MAC / "alife-collector.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _load_hakoniwa_collector(name: str = "hakoniwa_collector"):
    spec = importlib.util.spec_from_file_location(name, str(DEPLOY_MAC / "hakoniwa-collector.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class MockAWHandler(BaseHTTPRequestHandler):
    window_events = []
    afk_events = []
    buckets_data = {}
    delay_seconds = 0.0

    def log_message(self, format, *args):
        pass  # 抑制测试过程中的控制台输出

    def do_GET(self):
        if self.delay_seconds > 0:
            time.sleep(self.delay_seconds)

        parsed = urlparse(self.path)
        if parsed.path.rstrip("/") == "/api/0/buckets":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(self.buckets_data).encode("utf-8"))
            return

        if "/events" in parsed.path:
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            if "aw-watcher-window" in parsed.path:
                self.wfile.write(json.dumps(self.window_events).encode("utf-8"))
            elif "aw-watcher-afk" in parsed.path:
                self.wfile.write(json.dumps(self.afk_events).encode("utf-8"))
            else:
                self.wfile.write(b"[]")
            return

        self.send_response(404)
        self.end_headers()


@pytest.fixture
def mock_aw_server():
    server = HTTPServer(("127.0.0.1", 0), MockAWHandler)
    host, port = server.server_address
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    yield f"http://{host}:{port}", server
    server.shutdown()
    server.server_close()


def test_aw_anonymization_and_aggregation(mock_aw_server):
    """测试 ActivityWatch 数据脱敏与聚合：
    1. 真实数据结构包含极其敏感的窗口标题和 URL；
    2. 产出的 payload 仅包含 host, window_start, window_end, active_seconds, afk_seconds, apps；
    3. 序列化后的 JSON 字符串中零敏感标题/URL 泄露；
    4. 专注时长计算准确且扣除了 AFK 离开时段。
    """
    col = _load_collector("col_anon")
    url, _ = mock_aw_server

    MockAWHandler.buckets_data = {
        "aw-watcher-window_test-host": {
            "id": "aw-watcher-window_test-host",
            "type": "currentwindow",
            "client": "aw-watcher-window",
            "hostname": "test-host",
            "last_updated": "2026-11-11T19:00:00+00:00",
        },
        "aw-watcher-afk_test-host": {
            "id": "aw-watcher-afk_test-host",
            "type": "afkstatus",
            "client": "aw-watcher-afk",
            "hostname": "test-host",
            "last_updated": "2026-11-11T19:00:00+00:00",
        },
    }
    MockAWHandler.delay_seconds = 0.0

    # 18:00 - 19:00 (3600秒窗口):
    # Cursor: 18:00 - 18:30 (1800秒)；但在 18:10 - 18:20 (600秒) 处于 AFK，实际净专注 1200秒
    # Terminal: 18:30 - 19:00 (1800秒)；无 AFK，实际净专注 1800秒
    MockAWHandler.window_events = [
        {
            "id": 1,
            "timestamp": "2026-11-11T18:00:00+00:00",
            "duration": 1800.0,
            "data": {
                "app": "Cursor",
                "title": "Secret Bank Password - Chrome",
                "url": "https://secret-bank.internal/login",
            },
        },
        {
            "id": 2,
            "timestamp": "2026-11-11T18:30:00+00:00",
            "duration": 1800.0,
            "data": {
                "app": "Terminal",
                "title": "Top Secret Military Nuclear Codes - bash",
                "url": "ssh://root@example.com/classified",
            },
        },
    ]

    MockAWHandler.afk_events = [
        {
            "id": 101,
            "timestamp": "2026-11-11T18:10:00+00:00",
            "duration": 600.0,
            "data": {"status": "afk"},
        },
        {
            "id": 102,
            "timestamp": "2026-11-11T18:20:00+00:00",
            "duration": 600.0,
            "data": {"status": "not-afk"},
        },
    ]

    now = datetime(2026, 11, 11, 19, 10, tzinfo=timezone.utc)
    state = {"last_hour_end": "2026-11-11T18:00:00+00:00"}

    events, new_state = col.collect_activitywatch(
        aw_url=url,
        aw_state=state,
        host="test-host",
        now=now,
    )

    assert len(events) == 1
    evt = events[0]
    assert evt["source"] == "mac-collector"
    assert evt["kind"] == "activitywatch"
    assert evt["external_id"] == "aw:test-host:2026-11-11T18:00:00+00:00"

    payload = evt["payload"]
    # 严格检验 payload 允许的字段
    assert set(payload.keys()) == {
        "host",
        "window_start",
        "window_end",
        "active_seconds",
        "afk_seconds",
        "apps",
    }
    assert payload["host"] == "test-host"
    assert payload["window_start"] == "2026-11-11T18:00:00+00:00"
    assert payload["window_end"] == "2026-11-11T19:00:00+00:00"

    # 时长验证：AFK 600 秒，总活跃 3000 秒
    assert payload["afk_seconds"] == 600
    assert payload["active_seconds"] == 3000
    assert payload["apps"] == [
        {"app": "Terminal", "seconds": 1800},
        {"app": "Cursor", "seconds": 1200},
    ]

    # 【零泄露硬保证】检验：整个序列化 JSON 中绝不出现敏感窗口标题、URL 字符串
    dumped = json.dumps(evt, ensure_ascii=False)
    assert "Secret Bank Password" not in dumped
    assert "Top Secret Military" not in dumped
    assert "secret-bank.internal" not in dumped
    assert "topsecret.internal" not in dumped
    assert "https://" not in dumped
    assert "ssh://" not in dumped
    assert "title" not in payload
    assert "url" not in payload


def test_aw_port_closed_silent_downgrade():
    """端口关闭时（服务未启动）：2.0s 超时内完全静默跳过，不抛异常，不影响流程。"""
    col = _load_collector("col_closed")

    # 寻找一个未监听的空闲端口
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    closed_port = s.getsockname()[1]
    s.close()

    events, new_state = col.collect_activitywatch(
        aw_url=f"http://127.0.0.1:{closed_port}",
        aw_state={"last_hour_end": "2026-11-11T18:00:00+00:00"},
        host="test-host",
        now=datetime(2026, 11, 11, 19, 10, tzinfo=timezone.utc),
    )
    assert events == []
    assert new_state == {"last_hour_end": "2026-11-11T18:00:00+00:00"}


def test_aw_timeout_silent_downgrade(mock_aw_server):
    """ActivityWatch 响应超时（模拟延迟 >2.0s）：触发 2.0s 超时捕获，完全静默降级跳过。"""
    col = _load_collector("col_timeout")
    url, _ = mock_aw_server

    MockAWHandler.buckets_data = {"some": {}}
    MockAWHandler.delay_seconds = 2.5  # 超过 AW_TIMEOUT = 2.0

    t0 = time.time()
    events, new_state = col.collect_activitywatch(
        aw_url=url,
        aw_state={"last_hour_end": "2026-11-11T18:00:00+00:00"},
        host="test-host",
        now=datetime(2026, 11, 11, 19, 10, tzinfo=timezone.utc),
    )
    elapsed = time.time() - t0

    assert events == []
    assert new_state == {"last_hour_end": "2026-11-11T18:00:00+00:00"}
    # 验证在 2.0s 左右准时返回，没有发生未处理异常或挂死
    assert elapsed < 3.5


def test_aw_idempotent_reporting(mock_aw_server):
    """同一小时窗口二次运行幂等不重复上报：
    1. 第一次采集并上报后，状态记录 `last_hour_end`；
    2. 同一小时内再次执行，检测到无新增完成小时，返回 0 条新事件；
    3. 即使强制对相同窗口上报，external_id (aw:{host}:{window_start}) 保持绝对幂等。
    """
    col = _load_collector("col_idempotent")
    url, _ = mock_aw_server

    MockAWHandler.buckets_data = {
        "aw-watcher-window_test-host": {
            "id": "aw-watcher-window_test-host",
            "type": "currentwindow",
            "client": "aw-watcher-window",
            "hostname": "test-host",
        },
    }
    MockAWHandler.window_events = [
        {
            "id": 1,
            "timestamp": "2026-11-11T18:10:00+00:00",
            "duration": 300.0,
            "data": {"app": "Cursor"},
        }
    ]
    MockAWHandler.afk_events = []
    MockAWHandler.delay_seconds = 0.0

    now1 = datetime(2026, 11, 11, 19, 15, tzinfo=timezone.utc)
    state = {"last_hour_end": "2026-11-11T18:00:00+00:00"}

    # 第一次运行：成功采集 18:00-19:00
    events1, state1 = col.collect_activitywatch(
        aw_url=url,
        aw_state=state,
        host="test-host",
        now=now1,
    )
    assert len(events1) == 1
    assert state1["last_hour_end"] == "2026-11-11T19:00:00+00:00"

    # 第二次运行（仍在 19:xx 这一小时内）：已无未处理的完成小时，不重复产出
    now2 = datetime(2026, 11, 11, 19, 45, tzinfo=timezone.utc)
    events2, state2 = col.collect_activitywatch(
        aw_url=url,
        aw_state=state1,
        host="test-host",
        now=now2,
    )
    assert len(events2) == 0
    assert state2["last_hour_end"] == "2026-11-11T19:00:00+00:00"

    # 强制针对同一窗口生成事件，验证 external_id 完全一致
    forced_events, _ = col.collect_activitywatch(
        aw_url=url,
        aw_state={},
        host="test-host",
        window_start=datetime(2026, 11, 11, 18, 0, tzinfo=timezone.utc),
        window_end=datetime(2026, 11, 11, 19, 0, tzinfo=timezone.utc),
    )
    assert len(forced_events) == 1
    assert forced_events[0]["external_id"] == events1[0]["external_id"]


def test_hakoniwa_collector_alias():
    """验证 hakoniwa-collector.py 别名入口可用：
    1. 可正常导入并导出与 alife-collector.py 相同的采集函数；
    2. 可通过命令行脚本执行并正常退出。
    """
    hk_col = _load_hakoniwa_collector("hk_alias")

    # 验证核心导出函数与 alife-collector 一致
    assert callable(getattr(hk_col, "collect_activitywatch", None))
    assert callable(getattr(hk_col, "aggregate_aw_events", None))
    assert callable(getattr(hk_col, "photo_items", None))
    assert callable(getattr(hk_col, "changes", None))
    assert callable(getattr(hk_col, "main", None))

    # 验证命令行调用 --help 退出码为 0
    cmd = [sys.executable, str(DEPLOY_MAC / "hakoniwa-collector.py"), "--help"]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
    assert proc.returncode == 0
    assert "ActivityWatch" in proc.stdout or "--aw" in proc.stdout
