"""Kettu-only workshop_delivery state machine, deadline patrol, and delegate scope tests."""
from __future__ import annotations

import copy
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from hakoniwa import auth, nijika_bridge, plain_chat, t3_chat_bridge, t3_workspace as ws, workshop_delivery as flow, workshop_kettu as kettu, workshop_state
from hakoniwa.seal import Sealer
from test_workshop_origin_recall import _owner

BASE, FIRST, FIXED = (c * 40 for c in "abc")
BLUE = "antigravity_blue"
pytestmark = pytest.mark.asyncio(loop_scope="session")


def turn(tid, request, run, result, head, *, tests=True, path="core.py", status="completed", model="gemini-4-hydrogen"):
    report = {"result": result, "base": BASE, "head": head, "evidence": "缺少空输入" if result == "blocked" else "已复现"}

    def command(cmd, detail):
        return dict(type="command_execution", run_id=run, status="completed", command=cmd, detail=detail, exit_code=0)

    return {
        "meta": dict(
            thread_id=tid,
            environment_id=kettu.ENV_ID,
            status=status,
            latest_run_id=run,
            latest_user_message_id=request,
            provider=BLUE,
            model=model,
            project_id="p",
            worktree_path=f"/repo/worktrees/{tid}",
        ),
        "messages": [dict(role="assistant", run_id=run, text=json.dumps(report))],
        "activities": ([command("python -m pytest tests/test_core.py", "1 passed")] if tests else [])
        + [command("git rev-parse HEAD", head)],
        "git": {
            "files_changed": [path],
            "diff_excerpt": f"diff --git a/{path} b/{path}\n@@ -1 +1 @@\n-return None\n+return 1",
        },
    }


async def _attach_inbox_extra(conn, task_id, extra):
    await conn.execute(
        """UPDATE nijika_inbox SET payload=jsonb_set(payload,'{context}',
        (payload->'context') || $2::jsonb) WHERE id=$1""",
        task_id,
        extra,
    )


class Trial:
    def __init__(self, st):
        self.st = st
        self.launched: list[dict] = []
        self.sent: list[dict] = []
        self.who = auth.Principal("owner", "test")

    async def tick(self):
        await flow.patrol(self.st, wake=t3_chat_bridge.wake_nijika_for_t3_watch)

    async def start(self, **extra):
        return await ws.nijika_t3_op(
            self.st,
            self.who,
            op="deliver",
            prompt="修复空白再审查验收",
            project="箱庭",
            inject_capsule=False,
            **extra,
        )


async def setup(pool, settings, monkeypatch):
    t = Trial(SimpleNamespace(pool=pool, settings=settings, sealer=Sealer(settings.seal_key.get_secret_value())))
    async with pool.acquire() as c:
        t.chat = await c.fetchval("INSERT INTO chat_threads DEFAULT VALUES RETURNING id")
        t.mid, t.rid, t.task = await _owner(c, t.st, t.chat, "修复空白再审查验收")
        assert await flow.qualified(c, t.task, t.chat, t.st.sealer)
    monkeypatch.setattr(nijika_bridge, "current_mcp_turn_meta", lambda: dict(task_id=t.task, lane="chat"))
    monkeypatch.setattr(ws.http_core, "audit", AsyncMock())
    return t


async def test_extra_preserves_project_only_for_workshop_delegate():
    who = auth.Principal("owner", "test")
    focus = {"domain": "workshop_delegate", "app_label": "工坊", "title": "新委托 · 箱庭", "summary": "修空白", "project": "箱庭"}
    kept = await plain_chat._extra({"scope": {"area": "workshop", "object": ""}, "focus": focus}, who)
    assert kept["chat_scope"] == {"area": "workshop", "object": ""}
    assert kept["focus_context"]["project"] == "箱庭"

    same_thread = await plain_chat._extra({"scope": {"area": "workshop", "object": "kettu-studio:t0"}, "focus": focus}, who)
    assert "project" not in same_thread["focus_context"]

    non_delegate = await plain_chat._extra({"scope": {"area": "workshop", "object": ""}, "focus": {**focus, "domain": "workshop"}}, who)
    assert "project" not in non_delegate["focus_context"]


async def test_consume_enforces_revision_and_accept_test_evidence(settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    d = flow.initial(sealer, 1, "修空值", "req-1", "箱庭")
    bad = copy.deepcopy(turn("s1", "req-1", "req-1", "ready", FIRST))
    bad["activities"][-1]["detail"] = "9" * 40
    flow.consume(d, bad, sealer, "箱庭")
    assert d["phase"] == "blocked" and "不一致" in d["reason"]

    d2 = flow.initial(sealer, 1, "修空值", "req-1", "箱庭")
    flow.consume(d2, turn("s1", "req-1", "req-1", "ready", FIRST), sealer, "箱庭")
    assert d2["phase"] == "review" and d2["head"] == FIRST
    flow.consume(d2, turn("s2", "req-2", "req-2", "pass", FIRST, model="gemini-4-carbon"), sealer, "箱庭")
    assert d2["phase"] == "accept"
    flow.consume(d2, turn("s3", "req-3", "req-3", "pass", FIRST, tests=False, model="gemini-4-neon"), sealer, "箱庭")
    assert d2["phase"] == "blocked" and "验收未通过" in d2["reason"]


async def test_patrol_blocks_expired_kettu_commission_and_notifies_terminal(pool, settings, clean, monkeypatch):
    t = await setup(pool, settings, monkeypatch)
    async with pool.acquire() as c:
        await _attach_inbox_extra(c, t.task, {
            "chat_scope": {"area": "workshop", "object": ""},
            "focus_context": {"domain": "workshop_delegate", "project": "箱庭"},
        })
    opened = await kettu.start(t.st, task=t.task, chat=t.chat, project="箱庭", title="超时保护", goal="验证超时")
    assert opened["ok"]
    key = f"{kettu.ENV_ID}:{opened['root']}"
    async with pool.acquire() as c:
        watches = await workshop_state._load_nijika_watches(c)
        watches[key]["review_policy"]["delivery"]["started"] = (
            datetime.now(timezone.utc) - timedelta(hours=2)
        ).isoformat()
        await workshop_state._save_nijika_watches(c, watches)
    wake = AsyncMock()
    await flow.patrol(t.st, wake=wake)
    async with pool.acquire() as c:
        w = (await workshop_state._load_nijika_watches(c))[key]
    assert flow.state(w)["phase"] == "blocked" and "超过一小时" in flow.state(w)["reason"]
    await flow.patrol(t.st, wake=wake)
    wake.assert_awaited_once()
