"""回归测试：空间 SSE 代际断号快照自愈（gugu INV-5 最小子集）与先订阅后快照零丢事件契约。"""

from __future__ import annotations

import asyncio
from datetime import date
import json
from types import SimpleNamespace
from typing import Any

import pytest
from starlette.requests import Request
from starlette.responses import JSONResponse

from hakoniwa import http_core, living_desk, streams


def _parse_sse_frames(chunks: list[str]) -> list[dict[str, Any]]:
    raw = "".join(chunks)
    frames: list[dict[str, Any]] = []
    for block in raw.split("\n\n"):
        if not block.strip():
            continue
        frame: dict[str, Any] = {"id": None, "event": "message", "data": None}
        data_lines: list[str] = []
        for line in block.split("\n"):
            if line.startswith(":"):
                continue
            if line.startswith("id: "):
                frame["id"] = line[4:].strip()
            elif line.startswith("event: "):
                frame["event"] = line[7:].strip()
            elif line.startswith("data: "):
                data_lines.append(line[6:])
        if data_lines:
            frame["data"] = json.loads("\n".join(data_lines))
            frames.append(frame)
    return frames


def test_cursor_generation_and_overflow_detection():
    gen1 = streams.reset_space_generation("aaaa1111")
    assert gen1 == "aaaa1111"
    assert streams.space_cursor() == "aaaa1111:0"

    # 连续发布 35 条（超过旧实现 limit=20 上限），确认全部连续回放不截断
    for i in range(1, 36):
        ev = streams.publish_space_event("resource_changed", {"collection": "mail", "n": i})
        assert ev["id"] == i
        assert ev["gen"] == "aaaa1111"
        assert ev["cursor"] == f"aaaa1111:{i}"

    evs, needs_resync = streams.recent_space_events_checked("aaaa1111:5")
    assert needs_resync is False
    assert [e["id"] for e in evs] == list(range(6, 36))

    # 无新事件
    evs_same, needs_resync_same = streams.recent_space_events_checked("aaaa1111:35")
    assert needs_resync_same is False
    assert evs_same == []

    # 首次连接（空/0 游标）不触发 resync
    assert streams.recent_space_events_checked("") == ([], False)
    assert streams.recent_space_events_checked("0") == ([], False)
    assert streams.recent_space_events_checked(None) == ([], False)

    # 非法游标触发 resync
    assert streams.recent_space_events_checked("bad:cursor:xyz") == ([], True)
    assert streams.recent_space_events_checked("not-a-number") == ([], True)


def test_restart_generation_mismatch_and_legacy_numeric_last_event_id():
    # 重启前客户端停在 42（无论带代际还是旧纯数字）
    streams.reset_space_generation("old00001")
    for i in range(42):
        streams.publish_space_event("resource_changed", {"n": i + 1})

    # 模拟服务端重启：新代际 + seq 归零并新发 3 条
    streams.reset_space_generation("new00002")
    for i in range(3):
        streams.publish_space_event("resource_changed", {"after_restart": i + 1})

    # 1. 带旧代际游标 → 立即触发 resync
    evs_old_gen, resync_old_gen = streams.recent_space_events_checked("old00001:42")
    assert resync_old_gen is True
    assert evs_old_gen == []

    # 2. 旧纯数字 Last-Event-ID: 42（重启后 seq=3 < 42）→ 必须触发 resync，绝不能静默返回空漏收 1..3！
    evs_legacy, resync_legacy = streams.recent_space_events_checked("42")
    assert resync_legacy is True
    assert evs_legacy == []

    # 3. 兼容旧纯数字且在有效连续范围内（seq=1 < 3）→ 正常连续回放 2, 3
    evs_ok, resync_ok = streams.recent_space_events_checked("1")
    assert resync_ok is False
    assert [e["id"] for e in evs_ok] == [2, 3]


def test_ring_buffer_overflow_over_256_triggers_resync():
    streams.reset_space_generation("over0256")
    for i in range(1, 271):
        streams.publish_space_event("resource_changed", {"n": i})

    # 环形缓冲保留 15..270；客户端从 10 续传已出现 11..14 断号 → 必须触发 resync
    evs_gap, resync_gap = streams.recent_space_events_checked("over0256:10")
    assert resync_gap is True
    assert evs_gap == []

    # 客户端从 14 续传（最老留存是 15 == 14 + 1）→ 连续无断号，返回 15..270 全部 256 条
    evs_exact, resync_exact = streams.recent_space_events_checked("over0256:14")
    assert resync_exact is False
    assert len(evs_exact) == 256
    assert evs_exact[0]["id"] == 15
    assert evs_exact[-1]["id"] == 270


def _build_stream_endpoint():
    class _DummyPool:
        def acquire(self):
            class _Ctx:
                async def __aenter__(self):
                    return object()

                async def __aexit__(self, *_: Any):
                    return False

            return _Ctx()

    def _api_wrap(_scope: str):
        def _dec(fn):
            async def _inner(request: Request):
                who = SimpleNamespace(kind="owner", via="session", actor="owner")
                return await fn(request, who)
            return _inner
        return _dec

    routes = living_desk.build_routes(
        api_wrap=_api_wrap,
        state=SimpleNamespace(pool=_DummyPool(), sealer=object()),
        body_fn=lambda _req: {},
        json_fn=lambda code, data: JSONResponse(data, status_code=code),
        today_fn=lambda: date(2026, 12, 4),
    )
    return next(r.endpoint for r in routes if r.path == "/api/space/stream")


def _make_request(query: str = "", headers: dict[str, str] | None = None, disconnect_flag: list[bool] | None = None) -> Request:
    raw_headers = [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()]
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/api/space/stream",
        "query_string": query.encode(),
        "headers": raw_headers,
    }
    req = Request(scope)
    if disconnect_flag is not None:
        async def _is_disconnected() -> bool:
            return bool(disconnect_flag[0])
        req.is_disconnected = _is_disconnected  # type: ignore[method-assign]
    return req


@pytest.mark.asyncio
async def test_api_space_stream_once_resync_and_full_backlog(monkeypatch: pytest.MonkeyPatch):
    streams.reset_space_generation("live0001")
    for i in range(1, 31):
        streams.publish_space_event("resource_changed", {"collection": "workshop", "n": i})

    async def _fake_snap(_conn: Any, _sealer: Any, *, today_d: date) -> dict[str, Any]:
        return {"version": 7, "cards": [], "today": today_d.isoformat()}

    monkeypatch.setattr(living_desk, "get_desk_snapshot", _fake_snap)
    monkeypatch.setattr(living_desk, "desk_patch_payload", lambda snap: dict(snap))

    endpoint = _build_stream_endpoint()

    # 1. 跨重启旧数字 Last-Event-ID: 99 → 发出 desk_patch + space_resync
    resp = await endpoint(_make_request("once=1", headers={"Last-Event-ID": "99"}))
    chunks = [chunk async for chunk in resp.body_iterator]
    frames = _parse_sse_frames(chunks)
    assert [f["event"] for f in frames] == ["desk_patch", "space_resync"]
    assert frames[0]["id"] == "live0001:30"
    assert frames[1]["data"]["generation"] == "live0001"

    # 2. 同代际连续回放 25 条（> 旧 20 条限制）不截断
    resp2 = await endpoint(_make_request("once=1&since=live0001:5"))
    chunks2 = [chunk async for chunk in resp2.body_iterator]
    frames2 = _parse_sse_frames(chunks2)
    assert frames2[0]["event"] == "desk_patch"
    replayed = frames2[1:]
    assert len(replayed) == 25
    assert [f["id"] for f in replayed] == [f"live0001:{i}" for i in range(6, 31)]


@pytest.mark.asyncio
async def test_api_space_stream_subscribe_before_snapshot_never_drops_concurrent_event(monkeypatch: pytest.MonkeyPatch):
    """回归：先订阅后取快照，在 get_desk_snapshot 执行期间并发发布的事件绝不丢失、也不重复。"""
    streams.reset_space_generation("race0001")
    streams.publish_space_event("resource_changed", {"n": 1})

    monkeypatch.setattr(http_core, "server_stopping", lambda: False)
    monkeypatch.setattr(http_core, "STOP_POLL", 0.05)

    published_during_snap = False

    async def _slow_snap(_conn: Any, _sealer: Any, *, today_d: date) -> dict[str, Any]:
        nonlocal published_during_snap
        if not published_during_snap:
            published_during_snap = True
            # 模拟快照读取期间，另一协程并发广播了 seq=2 和 seq=3
            streams.publish_space_event("resource_changed", {"collection": "mail", "n": 2})
            streams.publish_space_event("wallpaper_patch", {"n": 3})
        return {"version": 12, "cards": []}

    monkeypatch.setattr(living_desk, "get_desk_snapshot", _slow_snap)
    monkeypatch.setattr(living_desk, "desk_patch_payload", lambda snap: dict(snap))

    disconnect = [False]
    endpoint = _build_stream_endpoint()
    resp = await endpoint(_make_request("", disconnect_flag=disconnect))

    collected: list[str] = []
    gen = resp.body_iterator
    try:
        # 期望依次收到：desk_patch (anchor seq=1), resource_changed (seq=2), wallpaper_patch (seq=3)
        for _ in range(3):
            chunk = await asyncio.wait_for(gen.__anext__(), timeout=1.5)
            collected.append(chunk)
    finally:
        disconnect[0] = True
        await gen.aclose()

    frames = _parse_sse_frames(collected)
    assert [f["event"] for f in frames] == ["desk_patch", "resource_changed", "wallpaper_patch"]
    assert [f["id"] for f in frames] == ["race0001:1", "race0001:2", "race0001:3"]
    assert frames[1]["data"]["n"] == 2
    assert frames[2]["data"]["n"] == 3
