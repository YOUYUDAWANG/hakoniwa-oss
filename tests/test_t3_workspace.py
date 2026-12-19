"""工坊统一接口层（Kettu-only）集成测试：
1. 前端提问意图守卫（space_t3_question_intent.mjs）；
2. 未启用/离线诚实回报 reachable=False，绝不伪造空列表或假成功；
3. 本人独占权限闸门（匿名/旁观/非 owner API key 一律 401/403）；
4. Mac Studio Kettu 全链路 HTTP 接口（overview / board / capabilities / search / archived / start / detail / send / interrupt / organize / diff / stream / capsule）；
5. 项目记忆胶囊隔离、后台自主硬护栏、台面活会话投影与工坊 sync_once 心跳巡检。
"""

from __future__ import annotations

import asyncio
import json
import pathlib
import subprocess
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from starlette.applications import Starlette

from hakoniwa import (
    auth,
    confirm_cards,
    heart,
    http_core,
    nijika_bridge,
    presence,
    t3_chat_bridge,
    t3_workspace,
    viewer,
    workshop_kettu,
    workshop_rules,
    workshop_state,
)
from hakoniwa.seal import Sealer, new_key


def test_t3_question_intent_browser_behavior():
    test_script = pathlib.Path(__file__).resolve().parent / "space_t3_question_intent.mjs"
    r = subprocess.run(["node", str(test_script)], capture_output=True, text=True, timeout=90)
    assert r.returncode == 0, (r.stdout + r.stderr)[-4000:]


def _make_app(pool, settings, principal, monkeypatch):
    seal = Sealer(settings.seal_key.get_secret_value())
    auth_fn = AsyncMock(side_effect=auth.AuthError("未登录")) if principal is None else AsyncMock(return_value=principal)
    st = SimpleNamespace(
        pool=pool,
        sealer=seal,
        settings=settings,
        auth=SimpleNamespace(principal=auth_fn),
        nenrin=None,
    )
    monkeypatch.setattr(http_core, "state", st)
    t3_workspace.bind_native_hooks(st)
    return st, Starlette(routes=t3_workspace.routes())


@pytest.mark.asyncio(loop_scope="session")
async def test_overview_honest_when_unconfigured_or_unreachable(pool, clean, settings, monkeypatch):
    workshop_kettu.reset_bridge_state()
    monkeypatch.setattr(settings, "workshop_kettu_enabled", False)
    owner = auth.Principal("owner", "kumo", frozenset({"read", "write", "sealed"}), "passkey")
    _, app = _make_app(pool, settings, owner, monkeypatch)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://local.test") as client:
        r = await client.get("/api/t3/overview")
        assert r.status_code == 200
        body = r.json()
        assert body["configured"] is False and body["reachable"] is False
        assert body["sampled_at"]

        monkeypatch.setattr(settings, "workshop_kettu_enabled", True)
        r2 = await client.get("/api/t3/overview")
        assert r2.status_code == 200
        b2 = r2.json()
        assert b2["configured"] is True and b2["reachable"] is False and b2["kettu_online"] is False
        assert "Mac Studio Kettu" in b2.get("detail", "")


@pytest.mark.asyncio(loop_scope="session")
async def test_owner_only_blocks_anonymous_viewer_and_api_keys(pool, clean, settings, monkeypatch):
    monkeypatch.setattr(settings, "workshop_kettu_enabled", True)
    for bad_who, expect_code in (
        (None, 401),
        (auth.Principal("viewer", "guest", frozenset({"read"}), "viewer"), 403),
        (auth.Principal("key", "ext-key", frozenset({"read", "write", "sealed"}), "key"), 403),
    ):
        _, app = _make_app(pool, settings, bad_who, monkeypatch)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://local.test") as client:
            assert (await client.get("/api/t3/overview")).status_code == expect_code
            assert (await client.get("/api/t3/board")).status_code == expect_code
            assert (await client.post("/api/t3/threads/start", json={"prompt": "test"})).status_code == expect_code


@pytest.mark.asyncio(loop_scope="session")
async def test_kettu_http_overview_board_detail_send_interrupt_organize_diff_and_start(pool, clean, settings, monkeypatch):
    workshop_kettu.reset_bridge_state()
    monkeypatch.setattr(settings, "workshop_kettu_enabled", True)
    monkeypatch.setattr(http_core, "audit", AsyncMock())
    owner = auth.Principal("owner", "kumo", frozenset({"read", "write", "sealed"}), "passkey")
    key = auth.Principal("key", "local", frozenset({"kettu_studio"}), "key", key_id=1)
    st, app = _make_app(pool, settings, owner, monkeypatch)

    now_iso = datetime.now(timezone.utc).isoformat()
    await workshop_kettu.exchange(st, key, {
        "op": "sync",
        "sampled_at": now_iso,
        "agents": [{"id": "antigravity", "name": "Antigravity", "status": "ready", "models": [{"id": "gemini-4-neon"}]}],
        "capabilities": {"ok": True, "environment_id": workshop_kettu.ENV_ID, "providers": [{"id": "antigravity"}]},
        "projects": [{"id": "kettu:箱庭", "title": "箱庭", "project": "箱庭", "workspace": "/repo"}],
        "threads": [
            {"thread_id": "ks-run", "title": "重做工坊", "project": "箱庭", "status": "running", "updated_at": now_iso},
            {"thread_id": "ks-wait", "title": "待确认", "project": "年轮", "status": "waiting", "has_pending_request": True, "updated_at": now_iso},
        ],
    })

    async def _fake_rpc(action: str, payload: dict, *, timeout: float = 25.0, **_kw):
        if action == "detail":
            return {"ok": True, "meta": {"thread_id": payload["thread_id"], "environment_id": workshop_kettu.ENV_ID, "status": "running"}, "messages": []}
        if action == "send":
            return {"ok": True, "thread_id": payload["thread_id"], "environment_id": workshop_kettu.ENV_ID, "status": "queued"}
        if action == "interrupt":
            return {"ok": True, "thread_id": payload["thread_id"], "environment_id": workshop_kettu.ENV_ID}
        if action == "organize":
            return {"ok": True, "thread_id": payload["thread_id"], "action": payload["action"]}
        if action == "diff":
            return {"ok": True, "thread_id": payload["thread_id"], "diff": "+hello\n"}
        if action == "start":
            return {"ok": True, "thread_id": "ks-started", "environment_id": workshop_kettu.ENV_ID, "status": "running"}
        if action == "search":
            return {"ok": True, "matches": [{"thread_id": "ks-run", "title": "重做工坊"}]}
        if action == "archived":
            return {"ok": True, "threads": [{"thread_id": "ks-old", "archived": True}]}
        raise AssertionError(f"unexpected action: {action}")

    monkeypatch.setattr(workshop_kettu, "rpc_call", _fake_rpc)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://local.test") as client:
        ov = (await client.get("/api/t3/overview")).json()
        assert ov["reachable"] is True and ov["kettu_online"] is True
        assert [t["thread_id"] for t in ov["threads"]] == ["ks-wait", "ks-run"]

        bd = (await client.get("/api/t3/board")).json()
        assert bd["reachable"] is True and bd["counts"]["running"] == 1 and bd["counts"]["waiting"] == 1

        caps = (await client.get("/api/t3/capabilities")).json()
        assert caps["environment_id"] == workshop_kettu.ENV_ID and caps["providers"]

        srch = (await client.get("/api/t3/search?q=工坊")).json()
        assert srch["matches"][0]["thread_id"] == "ks-run"

        arch = (await client.get("/api/t3/archived")).json()
        assert arch["threads"][0]["thread_id"] == "ks-old"

        det = (await client.get(f"/api/t3/threads/ks-run?env={workshop_kettu.ENV_ID}")).json()
        assert det["meta"]["thread_id"] == "ks-run"

        snd = (await client.post(f"/api/t3/threads/ks-run/send", json={"environment_id": workshop_kettu.ENV_ID, "message": "继续"})).json()
        assert snd["ok"] is True

        intr = (await client.post(f"/api/t3/threads/ks-run/interrupt", json={"environment_id": workshop_kettu.ENV_ID})).json()
        assert intr["ok"] is True

        org = (await client.post(f"/api/t3/threads/ks-run/organize", json={"environment_id": workshop_kettu.ENV_ID, "action": "settle"})).json()
        assert org["ok"] is True

        diff = (await client.get(f"/api/t3/threads/ks-run/diff?env={workshop_kettu.ENV_ID}")).json()
        assert "+hello" in diff["diff"]

        st_res = (await client.post("/api/t3/threads/start", json={"project": "箱庭", "prompt": "测试启动", "inject_capsule": False, "initial_message_id": "test-http-start-1"})).json()
        assert st_res["ok"] is True and st_res["thread_id"] == "ks-started"

        cap_res = (await client.get("/api/dev/t3-capsule?project=箱庭&task=修测试")).json()
        assert cap_res["ok"] is True and cap_res["project"] == "箱庭"
    workshop_kettu.reset_bridge_state()


@pytest.mark.asyncio(loop_scope="session")
async def test_capsule_copresence_and_bg_autonomy_guardrail(pool, clean, settings, monkeypatch):
    workshop_kettu.reset_bridge_state()
    monkeypatch.setattr(settings, "workshop_kettu_enabled", True)
    seal = Sealer(settings.seal_key.get_secret_value())
    st = SimpleNamespace(pool=pool, sealer=seal, settings=settings, nenrin=None)
    her = auth.Principal("nijika", "nijika", frozenset({"read", "write", "sealed", "nijika"}), "key")

    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO butler_notes(key, body, updated_at) VALUES ('lesson:exec:test', $1, now())",
            seal.seal("箱庭迁移不能跳过测试"),
        )
        await conn.execute(
            """INSERT INTO concerns(key, origin, title, why, status)
               VALUES ('c:hk-test', 'self', $1, $2, 'open')""",
            seal.seal("箱庭发版节奏"),
            seal.seal("记得先跑单测"),
        )
    cap = await t3_workspace.build_project_capsule(st, "箱庭", "发版", include_concerns=True)
    assert "箱庭迁移不能跳过测试" in cap and "箱庭发版节奏" in cap

    # 后台回合严禁擅动手动交互会话
    monkeypatch.setattr(nijika_bridge, "current_mcp_turn_meta", lambda: {"lane": "bg", "task_id": None})
    monkeypatch.setattr(
        workshop_kettu,
        "read_detail",
        AsyncMock(return_value={"meta": {"thread_id": "ks-manual", "title": "我手动开的会话", "is_dispatch": False}}),
    )
    blocked = await t3_workspace.nijika_t3_op(
        st, her, op="send", thread_id="ks-manual", environment=workshop_kettu.ENV_ID, message="擅自插话"
    )
    assert blocked["ok"] is False and blocked.get("blocked_by") == "bg_manual_thread_guard"


@pytest.mark.asyncio(loop_scope="session")
async def test_desk_live_t3_threads_and_merge_overview_threads(pool, clean, settings):
    seal = Sealer(new_key())
    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO t3_threads (environment_id, thread_id, environment_label, project, title_sealed, status, updated_at, synced_at)
               VALUES ('kettu-studio', 'ks-desk-1', 'Mac Studio · Kettu', '箱庭', $1, 'waiting', now(), now())""",
            seal.seal("台面可见工坊"),
        )
        live = await workshop_state.build_desk_live_threads(conn, seal, limit=4)
    assert len(live) == 1 and live[0]["t3_thread_id"] == "ks-desk-1" and live[0]["title"] == "台面可见工坊"

    merged = workshop_rules.merge_overview_threads(
        [{"environment_id": "e1", "thread_id": "t1", "project": "随手对话", "title": "修复年轮同步", "status": "running", "updated_at": "2026-12-16T01:00:00Z"}],
        [],
        [],
    )
    assert merged[0]["project"] == "年轮"


@pytest.mark.asyncio(loop_scope="session")
async def test_workshop_sync_once_patrols_kettu_and_reconciles_cards(pool, clean, settings, monkeypatch):
    workshop_kettu.reset_bridge_state()
    monkeypatch.setattr(settings, "workshop_kettu_enabled", True)
    seal = Sealer(settings.seal_key.get_secret_value())
    st = SimpleNamespace(pool=pool, sealer=seal, settings=settings)
    key = auth.Principal("key", "local", frozenset({"kettu_studio"}), "key", key_id=1)
    now_iso = datetime.now(timezone.utc).isoformat()
    await workshop_kettu.exchange(st, key, {
        "op": "sync",
        "sampled_at": now_iso,
        "threads": [{"thread_id": "ks-done", "title": "已完成", "project": "箱庭", "status": "completed", "settled": True, "updated_at": now_iso}],
    })
    cid = await t3_workspace.propose_thread_card(
        st,
        env_id=workshop_kettu.ENV_ID,
        env_label=workshop_kettu.ENV_LABEL,
        thread_id="ks-done",
        project="箱庭",
        title="旧提问",
        why="会话已收尾应自动销账",
        action={"type": "t3_respond", "environment_id": workshop_kettu.ENV_ID, "thread_id": "ks-done", "request_id": "req-old"},
    )
    assert cid is not None
    res = await t3_workspace.sync_once(st, run_governance=True)
    assert res["ok"] is True and res["kettu_online"] is True and res["cards_withdrawn"] == 1
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT status FROM butler_items WHERE id=$1", cid) == "expired"
    workshop_kettu.reset_bridge_state()
