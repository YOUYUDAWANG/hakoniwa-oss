"""实验 B 回归测试：高敏跨场景隔离（together 最小权限、related_concerns 门禁、记忆工作分舱）与潜意识快道并行不阻塞。"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import stat
from pathlib import Path
from typing import Any

import httpx
import pytest
from starlette.testclient import TestClient

from fakes import FakeNenrin
from hakoniwa import context_builder as cb, heart, nenrin, nijika_bridge, server, together
from hakoniwa.auth import create_key
from hakoniwa.seal import Sealer

ROOT = Path(__file__).resolve().parents[1]


def _load_daemon():
    spec = importlib.util.spec_from_file_location("exp_b_daemon", ROOT / "deploy" / "runtime" / "nijika_hermes_daemon.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.asyncio(loop_scope="session")
async def test_together_only_key_cannot_reach_sealed_or_nijika_resources(pool, clean, settings, monkeypatch):
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        await together.say(c, sealer, "爱丽丝，今天天气不错")
        alice_min = await create_key(c, "alice-minimal", ["together"])
    h = {"Authorization": f"Bearer {alice_min}"}
    with TestClient(server.build_app(settings)) as tc:
        # 1. 仅持 together 作用域可以正常取信和交回全文
        r_take = tc.post("/api/together/letters/take", headers=h)
        assert r_take.status_code == 200 and len(r_take.json()["letters"]) == 1
        tid = r_take.json()["letters"][0]["id"]
        r_save = tc.post("/api/together/talks", headers=h, json={
            "talk_id": tid,
            "lines": [{"who": "虹夏", "text": "爱丽丝，今天天气不错"}, {"who": "爱丽丝", "text": "对呀！"}],
        })
        assert r_save.status_code == 200
        # 2. 绝不能访问任何封存/敏感/虹夏接口或阅读完整对话历史
        assert tc.get("/api/together/talks", headers=h).status_code == 403
        assert tc.get("/api/inventory", headers=h).status_code == 403
        mcp_r = tc.post(
            "/mcp",
            headers={**h, "Accept": "application/json, text/event-stream", "Content-Type": "application/json"},
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "hakoniwa_nijika_context", "arguments": {}}},
        )
        assert mcp_r.status_code == 200
        assert mcp_r.json()["result"].get("isError") is True


@pytest.mark.asyncio(loop_scope="session")
async def test_claim_one_hides_related_concerns_for_work_or_non_sealed_tasks(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        await heart.add(c, sealer, "self", "proj:secret", "箱庭私密挂念", why="个人敏感财务细节")
        tid_work = await nijika_bridge.enqueue_task(
            c, sealer, task_kind="agent_note", prompt="检查构建", sender="key:ci",
            job="check", context={"scope": "work", "project": "箱庭", "concern_key": "proj:secret", "_caller_scopes": ["read"]},
        )
        tid_private = await nijika_bridge.enqueue_task(
            c, sealer, task_kind="agent_note", prompt="查挂念", sender="owner",
            job="check", context={"concern_key": "proj:secret", "_caller_scopes": ["nijika", "sealed"]},
        )
    task_work = await nijika_bridge._claim_one(pool, sealer, lane="bg")
    assert task_work is not None and task_work["task_id"] == tid_work
    assert "related_concerns" not in task_work["context"]
    task_priv = await nijika_bridge._claim_one(pool, sealer, lane="bg")
    assert task_priv is not None and task_priv["task_id"] == tid_private
    assert task_priv["context"].get("related_concerns")


@pytest.mark.asyncio(loop_scope="session")
async def test_context_builder_work_scope_isolates_private_observations(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        tid = await c.fetchval("INSERT INTO chat_threads(title) VALUES ('') RETURNING id")
        parent = None
        for text, context in [("今天存了私房钱 50 万日元", {"sensitive": True}), ("今天下午去了下北泽听演出", {})]:
            rid = await c.fetchval(
                "INSERT INTO butler_runs(job, trigger, model, status, request_context) "
                "VALUES ('ask','owner','hermes','done',$1) RETURNING id", sealer.seal(json.dumps(context)),
            )
            user_id = await c.fetchval(
                "INSERT INTO chat_messages(thread_id,parent_id,role,speaker,parts,status) "
                "VALUES ($1,$2,'user','user',$3,'done') RETURNING id",
                tid, parent, sealer.seal(json.dumps([{"type": "text", "text": text}])),
            )
            parent = await c.fetchval(
                "INSERT INTO chat_messages(thread_id,parent_id,role,speaker,parts,status,run_id) "
                "VALUES ($1,$2,'assistant','nijika',$3,'done',$4) RETURNING id",
                tid, user_id, sealer.seal(json.dumps([{"type": "text", "text": "收到"}])), rid,
            )
        await cb.observe_incremental(c, sealer)
        normal = await cb.build_for_user_chat(c, sealer, user_text="最近怎么样", mode="inject")
        assert any("下北泽" in line for line in normal.observations)
        assert not any("私房钱" in line for line in normal.observations)

        work = await cb.build_for_user_chat(c, sealer, user_text="部署脚本怎么改", scope="work", mode="inject")
        assert work.intent == "work_scoped"
        assert work.observations == []
        assert work.inner == {}


@pytest.mark.asyncio(loop_scope="session")
async def test_subconscious_lane_exclusivity_and_shared_poll_compat(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        tid_sched = await nijika_bridge.enqueue_task(
            c, sealer, task_kind="scheduled_job", prompt="早报", sender="schedule", job="morning", priority="normal",
        )
        tid_sub = await nijika_bridge.enqueue_task(
            c, sealer, task_kind="agent_note", prompt="查刚那笔账", sender="subconscious", job="subconscious", priority="urgent",
        )
    # 1. subconscious 专用车道精准认领潜意识任务，不抢早报
    t1 = await nijika_bridge._claim_one(pool, sealer, lane="subconscious")
    assert t1 is not None and t1["task_id"] == tid_sub
    assert await nijika_bridge._claim_one(pool, sealer, lane="subconscious") is None
    # 普通后台只领早报；单车道客户端仍可通过 all 认领潜意识任务。
    async with pool.acquire() as c:
        tid_sub2 = await nijika_bridge.enqueue_task(
            c, sealer, task_kind="agent_note", prompt="再查一句歌词", sender="subconscious", job="subconscious", priority="urgent",
        )
    t2 = await nijika_bridge._claim_one(pool, sealer, lane="bg")
    assert t2 is not None and t2["task_id"] == tid_sched
    assert await nijika_bridge._claim_one(pool, sealer, lane="bg") is None
    t3 = await nijika_bridge._claim_one(pool, sealer, lane="all")
    assert t3 is not None and t3["task_id"] == tid_sub2


@pytest.mark.asyncio
async def test_daemon_subconscious_lane_does_not_wait_on_bg_lock_and_writes_0600(tmp_path):
    mod = _load_daemon()
    bg_started = asyncio.Event()
    release_bg = asyncio.Event()

    class _SlowBgAgent:
        model = "test-model"
        session_id = "bg"
        _persist_disabled = True
        def run_conversation(self, **_kw: Any) -> dict[str, Any]:
            return {"final_response": "早报写完了", "messages": []}

    class _FastSubAgent:
        model = "test-model"
        session_id = "sub"
        _persist_disabled = True
        def run_conversation(self, **_kw: Any) -> dict[str, Any]:
            return {"final_response": "查好了，380 日元", "messages": []}

    class _ChatAgent:
        model = "test-model"
        session_id = "chat"

    daemon = mod.NijikaHermesDaemon(
        agent=_ChatAgent(),
        bg_agent=_SlowBgAgent(),
        subconscious_agent=_FastSubAgent(),
        session_db=None,
        initial_session_id="s-main",
        sock_path=tmp_path / "hermes.sock",
        main_session_file=tmp_path / "main_session",
        bg_digests_file=tmp_path / "pending_bg_digests.json",
        socket_group=None,
    )
    daemon._append_bg_digest("私密摘要测试")
    daemon._save_frozen_prefixes()
    assert stat.S_IMODE((tmp_path / "pending_bg_digests.json").stat().st_mode) == 0o600
    assert stat.S_IMODE((tmp_path / "nijika_frozen_prefixes.json").stat().st_mode) == 0o600

    class _DummyWriter:
        def __init__(self) -> None:
            self.events: list[dict[str, Any]] = []
        def write(self, data: bytes) -> None:
            for line in data.decode("utf-8").splitlines():
                if line.strip():
                    self.events.append(json.loads(line))
        async def drain(self) -> None:
            pass

    async def _hold_bg() -> None:
        async with daemon._bg_lock:
            bg_started.set()
            await release_bg.wait()

    holder = asyncio.create_task(_hold_bg())
    await bg_started.wait()
    try:
        w = _DummyWriter()
        await asyncio.wait_for(
            daemon._handle_run_turn(w, {
                "task_id": 901, "run_id": None, "kind": "agent_note", "job": "subconscious",
                "prompt": "查这笔账", "context": {"user_origin": True}, "persist_history": False,
            }),
            timeout=2.0,
        )
        started_ev = next(e for e in w.events if e.get("event") == "started")
        done_ev = next(e for e in w.events if e.get("event") == "done")
        assert started_ev["lane"] == "subconscious"
        assert done_ev["status"] == "done" and "380" in done_ev["reply"]
    finally:
        release_bg.set()
        await holder
