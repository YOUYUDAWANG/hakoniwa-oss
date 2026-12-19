"""主聊影音工具的完整 status 调用。只注入合成行与媒体传输；不连库、容器、模型。"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from time import perf_counter
from types import SimpleNamespace

import pytest
from starlette.requests import Request

from hakoniwa import cinema_media, mcp_tools
from hakoniwa.auth import Principal


class Rows:
    """两条独立提交和一条订阅需要分别更新。"""
    def __init__(self, jobs, subs):
        self.jobs = jobs
        self.subs = subs
        self.updates = []
        self.audits = []

    def acquire(self):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        pass

    async def fetch(self, sql, *_):
        if "AND status IN" not in sql:  # 列表查询不向此次计数引入 Emby
            return []
        if "FROM cinema_media_jobs" in sql:
            return [dict(id=i, title=t, status="submitted") for i, t in enumerate(self.jobs, 1)]
        assert "FROM cinema_subscriptions" in sql
        return [dict(id=i, title=t, status="subscribed", tmdb_id=None, strm_files=0, message="")
                for i, t in enumerate(self.subs, 10)]

    async def execute(self, sql, *args):
        if "INSERT INTO audit_log" in sql:
            self.audits.append(args[1])
        else:
            assert "UPDATE cinema_" in sql
            self.updates.append(args[0])
            return "UPDATE 1"


@pytest.fixture
def query(monkeypatch):
    who = Principal("owner", "synthetic")
    ctx = SimpleNamespace(request_context=SimpleNamespace(
        request=Request({"type": "http", "state": {"principal": who}, "headers": []})))

    async def ask(title, rows, source):
        state = SimpleNamespace(pool=rows, settings=SimpleNamespace(emby_key_file=""),
                                brain=SimpleNamespace(now_fn=lambda: datetime.now(timezone.utc)),
                                cinema_media_transport=source)
        monkeypatch.setattr(mcp_tools, "_state", state)
        return await mcp_tools.hakoniwa_nijika_cinema("status", ctx, title=title)
    return ask


async def test_status_one_snapshot_per_request(query):
    rows = Rows(["合成甲", "合成甲"], ["合成甲"])
    calls = []

    async def source(op, payload):
        calls.append((op, payload))
        if op == "library_check":
            await asyncio.sleep(.060)
            return {"recognized": True, "in_library": present, "episodes": [1] if present else []}
        assert op in ("offline_status", "subscribe_status")
        return {}

    for present in (False, True):
        calls.clear()
        rows.updates.clear()
        start = perf_counter()
        reply = await query("合成甲", rows, source)
        elapsed = (perf_counter() - start) * 1000
        assert reply["library_check"]["in_library"] is present
        assert reply["refresh"]["updated"] == int(present) * 2
        assert reply["subscription_refresh"]["details"][0]["episodes"] == ([1] if present else [])
        assert rows.updates == [1, 2, 10]
        checks = [args for op, args in calls if op == "library_check"]
        print(f"synthetic status: checks={len(checks)}, source_calls={len(calls)}, tool_result_ms={elapsed:.1f}")
        assert checks == [{"title": "合成甲"}]
        assert [op for op, _ in calls if op != "library_check"] == ["offline_status", "subscribe_status"]
    assert rows.audits == ["mcp:nijika_cinema:status"] * 2


@pytest.mark.parametrize("first", [
    cinema_media.CinemaMediaError("合成断线"), {"error": "失败"}, {},
    {"recognized": False, "in_library": False},
    {"recognized": True, "in_library": True, "ok": False},
    {"recognized": True, "in_library": True, "stale": True},
    {"recognized": True, "in_library": True, "partial": True},
    {"recognized": True, "in_library": True, "unavailable": True},
    {"recognized": True, "in_library": True, "error": "失败"},
])
async def test_status_retry_and_distinct_episode(query, first):
    a, b = "合成甲 S01E01", "合成甲 S01E02"
    checks = []

    async def source(op, payload):
        if op != "library_check":
            return {}
        checks.append(payload["title"])
        if len(checks) == 1:
            if isinstance(first, Exception):
                raise first
            return first
        return {"recognized": True, "in_library": payload["title"] == b,
                "title": "合成甲", "tmdb_id": 11, "requested_season": 1,
                "requested_episode": 2 if payload["title"] == b else 1, "seasons": {"S01": [2]}}

    reply = await query(a, Rows([a, b, a], [b]), source)
    assert checks == [a, b, a]
    assert reply["library_check"]["in_library"] is False
    assert reply["subscription_refresh"]["details"][0]["status"] == "in_library"


async def test_status_offline_never_reuses_preceding_success_or_subscription(query):
    checks = 0

    async def source(op, payload):
        nonlocal checks
        if op == "library_check":
            checks += 1
            if checks > 1:
                raise cinema_media.CinemaMediaError("合成断线")
            return {"recognized": True, "in_library": True}
        if op == "subscribe_status":
            return {"library_check": {"recognized": True, "in_library": True}}
        return {}

    assert (await query("甲", Rows([], []), source))["library_check"]["in_library"]
    reply = await query("甲", Rows(["甲", "甲"], ["甲"]), source)
    assert reply["library_check"] == {"error": "合成断线"}
    assert checks == 5  # 第一轮一次；本轮失联的四次查证均不可吞掉。


async def test_regular_client_has_no_snapshot():
    calls = []

    async def source(op, payload):
        calls.append(op)
        return {"recognized": True, "in_library": len(calls) > 1}

    client = cinema_media.Client(SimpleNamespace(), transport=source)
    assert not (await client.library_check("甲"))["in_library"]
    assert (await client.library_check("甲"))["in_library"]
