from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

import pytest

from hakoniwa import chat_side_tasks, t3_chat_bridge


@pytest.mark.asyncio
async def test_background_delivery_needs_explicit_owner_decision_or_native_run_evidence(monkeypatch):
    now = datetime.now(timezone.utc)
    recent = now - timedelta(seconds=15)

    def delivery(i, state, **kwargs):
        return {"id": i, "state": state, "item_id": None, "event_id": "", "updated_at": recent,
                "created_at": recent, "project": "Fixture", "title": str(i), **kwargs}

    deliveries = [
        delivery(1, "running", branch="same-branch"),
        delivery(2, "conflict_blocked"),
        delivery(3, "ready", origin="self-evolve"),
        delivery(4, "ready"),
        delivery(5, "running", raw_evidence=[{"_meta": {"t3_thread_id": "t-first"}}]),
    ]
    projection = [
        {"environment_id": "fixture-device", "thread_id": "t-first", "status": "running",
         "active_run_id": "r1", "latest_run_id": "r1", "synced_at": recent, "updated_at": recent},
    ]
    sample = [{"environment_id": "fixture-device", "thread_id": "t-first", "status": "running",
               "branch": "same-branch", "project": "Fixture", "is_dispatch": True}]

    class Conn:
        async def fetch(self, sql, *args):
            if "FROM t3_threads" in sql:
                return projection
            if "FROM dev_deliverables" in sql:
                return deliveries
            assert any(name in sql for name in ("nijika_inbox", "butler_items")), sql
            return []

    # Use the real deliverable formatter for owner decisions; only bind the synthetic ID.
    original = chat_side_tasks.t3_dispatch.format_deliverable

    def format_delivery(row):
        out = original(row)
        if row["id"] == 5:
            out["t3_thread_id"] = "t-first"
        return out

    monkeypatch.setattr(chat_side_tasks.t3_dispatch, "format_deliverable", format_delivery)
    monkeypatch.setattr(chat_side_tasks.t3_dispatch, "get_fresh_t3_active_threads", AsyncMock(return_value={"threads": sample}))
    monkeypatch.setattr(chat_side_tasks.workshop_state, "_has_projection_table", AsyncMock(return_value=True))
    monkeypatch.setattr(chat_side_tasks.gdrive_ops, "list_transfer_jobs", AsyncMock(return_value=[]))
    monkeypatch.setattr(chat_side_tasks.t3_workspace, "collect_watched_t3_tasks", AsyncMock(return_value=[]))

    tasks, _ = await chat_side_tasks.collect_background_tasks(Conn(), None, None)
    by_id = {t["id"]: t for t in tasks}
    assert by_id["deliverable:1"]["phase"] == "queued"  # Same branch alone proves nothing.
    assert by_id["deliverable:2"]["phase"] == "stalled"
    assert by_id["deliverable:3"]["phase"] == "waiting" and not by_id["deliverable:3"]["needs_owner"]
    assert by_id["deliverable:4"]["phase"] == "waiting" and by_id["deliverable:4"]["needs_owner"]
    assert by_id["deliverable:5"]["phase"] == "running"
    assert by_id["deliverable:5"]["updated_at"] == recent.isoformat(timespec="seconds")
    assert tasks[0]["id"] == "deliverable:4"


def test_native_chat_status_requires_same_active_run_and_fresh_progress():
    now = datetime.now(timezone.utc)
    current = {"status": "running", "active_run_id": "r2", "latest_run_id": "r2",
               "synced_at": now - timedelta(seconds=10), "updated_at": now - timedelta(seconds=30)}
    assert t3_chat_bridge.chat_execution_sample(current, now)
    assert not t3_chat_bridge.chat_execution_sample({**current, "latest_run_id": "r1"}, now)
    assert not t3_chat_bridge.chat_execution_sample({**current, "active_run_id": ""}, now)
    assert not t3_chat_bridge.chat_execution_sample({**current, "status": "queued"}, now)
    assert not t3_chat_bridge.chat_execution_sample({**current, "updated_at": now - timedelta(minutes=3)}, now)

    waiting = {**current, "status": "waiting", "has_pending_request": True}
    assert not t3_chat_bridge._chat_owner_request(waiting, now)
    waiting["pending_request"] = {"request_id": "synthetic-approval-1"}
    assert t3_chat_bridge._chat_owner_request(waiting, now)
    assert not t3_chat_bridge._chat_owner_request({**waiting, "synced_at": now - timedelta(minutes=3)}, now)
    assert not t3_chat_bridge._chat_owner_request({**waiting, "latest_run_id": "r1"}, now)
