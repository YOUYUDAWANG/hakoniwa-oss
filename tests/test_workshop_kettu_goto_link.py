"""Tests for Kettu workshop receipt goto links (thread_id / env_id resolution, blocked terminal preservation, dirty data, & 404/502 classification)."""
from __future__ import annotations

import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from hakoniwa import http_core, nijika_bridge, t3_chat_bridge, t3_workspace, workshop_delivery, workshop_kettu


class _FakeConn:
    def __init__(self) -> None:
        self.fetchrow = AsyncMock(return_value={"recent_total": 0, "in_progress_or_delivered": False})
        self.execute = AsyncMock(return_value="UPDATE 0")

    @asynccontextmanager
    async def transaction(self):
        yield self


class _FakePool:
    def __init__(self, conn: _FakeConn) -> None:
        self._conn = conn

    @asynccontextmanager
    async def acquire(self):
        yield self._conn


def test_resolve_workshop_goto_target_preserves_kettu_session_and_fallback():
    # 1. Regular Kettu watch (no delivery): keep (thread_id, env_id)
    assert t3_chat_bridge._resolve_workshop_goto_target(
        {"origin": "chat"}, "sess-kettu-1", "kettu-studio"
    ) == ("sess-kettu-1", "kettu-studio")

    # 2. Kettu delivery with active session: jump straight to delivery.session instead of root id
    assert t3_chat_bridge._resolve_workshop_goto_target(
        {
            "origin": "chat",
            "review_policy": {
                "delivery": {
                    "engine": "kettu",
                    "initial_request": "order-root-1",
                    "session": "sess-live-42",
                    "steps": [{"role": "develop", "thread": "sess-dev-1"}],
                }
            },
        },
        "order-root-1",
        "kettu-studio",
    ) == ("sess-live-42", "kettu-studio")

    # 3. Completed Kettu delivery where session was popped: use latest step thread
    assert t3_chat_bridge._resolve_workshop_goto_target(
        {
            "origin": "chat",
            "review_policy": {
                "delivery": {
                    "engine": "kettu",
                    "initial_request": "order-root-2",
                    "phase": "done",
                    "steps": [
                        {"role": "develop", "thread": "sess-dev-10", "result": "ready"},
                        {"role": "accept", "thread": "sess-acc-11", "result": "pass"},
                    ],
                }
            },
        },
        "order-root-2",
        "kettu-studio",
    ) == ("sess-acc-11", "kettu-studio")

    # 4. Blocked Kettu delivery after step A passed and step B failed: flow.stop records terminal_session=B
    blocked_d = {
        "engine": "kettu",
        "initial_request": "order-root-b",
        "phase": "review",
        "session": "sess-review-B",
        "steps": [{"role": "develop", "thread": "sess-dev-A", "result": "ready"}],
    }
    workshop_delivery.stop(blocked_d, "审查阶段异常中断")
    blocked_d.pop("session", None)
    assert blocked_d.get("terminal_session") == "sess-review-B"
    assert t3_chat_bridge._resolve_workshop_goto_target(
        {"origin": "chat", "review_policy": {"delivery": blocked_d}},
        "order-root-b",
        "kettu-studio",
    ) == ("sess-review-B", "kettu-studio")

    # 5. Blocked Kettu delivery where step B failed BEFORE starting (no terminal_session, only passed step A):
    #    must fall back to overview ("") instead of misleadingly opening step A!
    assert t3_chat_bridge._resolve_workshop_goto_target(
        {
            "origin": "chat",
            "review_policy": {
                "delivery": {
                    "engine": "kettu",
                    "initial_request": "order-root-pre-b",
                    "phase": "blocked",
                    "steps": [{"role": "develop", "thread": "sess-dev-A", "result": "ready"}],
                }
            },
        },
        "order-root-pre-b",
        "kettu-studio",
    ) == ("", "kettu-studio")

    # 6. Pre-start blocked Kettu delivery with no steps: omit root id
    assert t3_chat_bridge._resolve_workshop_goto_target(
        {
            "origin": "chat",
            "review_policy": {
                "delivery": {
                    "engine": "kettu",
                    "initial_request": "order-root-3",
                    "phase": "blocked",
                    "steps": [],
                }
            },
        },
        "order-root-3",
        "kettu-studio",
    ) == ("", "kettu-studio")

    # 7. Direct minimal Kettu delivery without initial_request/phase: preserve thread_id
    assert t3_chat_bridge._resolve_workshop_goto_target(
        {"origin": "chat", "review_policy": {"delivery": {"engine": "kettu"}}},
        "sess-direct-9",
        "kettu-studio",
    ) == ("sess-direct-9", "kettu-studio")


def test_resolve_workshop_goto_target_handles_dirty_payloads_safely():
    # Non-dict review_policy, non-list steps, dict session, session == initial_request must never raise
    assert t3_chat_bridge._resolve_workshop_goto_target(
        {"origin": "chat", "review_policy": "corrupted"}, "sess-1", "kettu-studio"
    ) == ("sess-1", "kettu-studio")
    assert t3_chat_bridge._resolve_workshop_goto_target(
        {
            "origin": "chat",
            "review_policy": {
                "delivery": {
                    "engine": "kettu",
                    "initial_request": "root-dirty",
                    "phase": "blocked",
                    "session": {"id": "not-a-str"},
                    "steps": 2,
                }
            },
        },
        "root-dirty",
        "kettu-studio",
    ) == ("", "kettu-studio")
    assert t3_chat_bridge._resolve_workshop_goto_target(
        {
            "origin": "chat",
            "review_policy": {
                "delivery": {
                    "engine": "kettu",
                    "initial_request": "root-same",
                    "phase": "develop",
                    "session": "root-same",
                    "steps": ["bad-step", {"thread": 123}],
                }
            },
        },
        "root-same",
        "kettu-studio",
    ) == ("", "kettu-studio")

    # P2-01: stop() with non-string session must NOT stringify dict into terminal_session
    dirty_d = {"engine": "kettu", "initial_request": "root-bad", "phase": "develop", "session": {"id": "bad"}, "steps": []}
    workshop_delivery.stop(dirty_d, "脏会话异常")
    assert "terminal_session" not in dirty_d
    assert t3_chat_bridge._resolve_workshop_goto_target(
        {"origin": "chat", "review_policy": {"delivery": dirty_d}},
        "root-bad",
        "kettu-studio",
    ) == ("", "kettu-studio")


@pytest.mark.asyncio
async def test_wake_nijika_for_t3_watch_keeps_kettu_goto_thread_and_env(monkeypatch):
    conn = _FakeConn()
    pool = _FakePool(conn)
    st = SimpleNamespace(pool=pool, sealer=object())
    captured: list[dict] = []

    async def fake_enqueue(_conn, _sealer, **kwargs):
        captured.append(kwargs)
        return 101

    monkeypatch.setattr(nijika_bridge, "enqueue_task", fake_enqueue)

    # Case A: Completed Kettu delivery with step thread -> goto carries real Kettu session id + env_id
    ok = await t3_chat_bridge.wake_nijika_for_t3_watch(
        st,
        env_id=workshop_kettu.ENV_ID,
        env_label=workshop_kettu.ENV_LABEL,
        thread_id="order-root-k",
        project="箱庭",
        title="跳转工坊优化",
        status="completed",
        summary="验收通过",
        watch={
            "origin": "chat",
            "tell_thread": 7,
            "review_policy": {
                "delivery": {
                    "engine": "kettu",
                    "initial_request": "order-root-k",
                    "phase": "done",
                    "steps": [{"role": "develop", "thread": "sess-kettu-dev-88", "result": "ready"}],
                }
            },
        },
        sig="delivery:1:done",
    )
    assert ok is True
    assert len(captured) == 1
    gotos = [p for p in (captured[0]["context"].get("extra_parts") or []) if p.get("type") == "goto"]
    assert gotos == [{
        "type": "goto",
        "page": "workshop",
        "label": "工坊",
        "thread_id": "sess-kettu-dev-88",
        "env_id": "kettu-studio",
    }]

    # Case B: Pre-start blocked Kettu delivery -> goto explicitly marks overview=True & omits bogus root id
    ok2 = await t3_chat_bridge.wake_nijika_for_t3_watch(
        st,
        env_id=workshop_kettu.ENV_ID,
        env_label=workshop_kettu.ENV_LABEL,
        thread_id="order-root-prestart",
        project="箱庭",
        title="启动前失败",
        status="failed",
        summary="未启动",
        watch={
            "origin": "chat",
            "tell_thread": 7,
            "review_policy": {
                "delivery": {
                    "engine": "kettu",
                    "initial_request": "order-root-prestart",
                    "phase": "blocked",
                    "steps": [],
                }
            },
        },
        sig="delivery:1:blocked",
    )
    assert ok2 is True
    gotos2 = [p for p in (captured[1]["context"].get("extra_parts") or []) if p.get("type") == "goto"]
    assert gotos2 == [{
        "type": "goto",
        "page": "workshop",
        "label": "工坊",
        "overview": True,
        "env_id": "kettu-studio",
    }]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("err_detail", "expected_status", "expected_code"),
    [
        ("Session not found on Mac Studio Kettu", 404, "thread_not_found"),
        ("找不到对应的 Mac Studio Kettu 会话", 404, "thread_not_found"),
        ("Method not found: detail", 502, "t3_thread"),
        ("Mac Studio Kettu 暂时离线", 502, "t3_thread"),
        ("上游未同步超时", 502, "t3_thread"),
        ("HTTP 404 Not Found: /mcp", 502, "t3_thread"),
        ("找不到 Kettu 桥接服务", 502, "t3_thread"),
        ("request timed out (id=4042)", 502, "t3_thread"),
    ],
)
async def test_api_thread_detail_strict_404_vs_502_classification(
    monkeypatch, err_detail: str, expected_status: int, expected_code: str
):
    who = SimpleNamespace(is_owner=True, is_viewer=False, name="owner")
    req = SimpleNamespace(path_params={"thread_id": "sess-missing"}, query_params={"env": "kettu-studio"})
    monkeypatch.setattr(http_core, "state", SimpleNamespace())
    monkeypatch.setattr(
        t3_workspace,
        "_read_thread_unified",
        AsyncMock(side_effect=t3_workspace.WorkshopError(err_detail)),
    )
    resp = await t3_workspace.api_thread_detail(req, who)
    assert resp.status_code == expected_status
    body = json.loads(resp.body)
    assert body["error"] == expected_code
