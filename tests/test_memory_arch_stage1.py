"""2026-11-26 记忆与存储统一架构治本（阶段 1）回归测试。"""

from __future__ import annotations

import json
from datetime import date, datetime, timezone
from types import SimpleNamespace

import pytest

from hakoniwa import event_coalescer, events, follow, insight, nijika_mcp
from hakoniwa.auth import Principal
from hakoniwa.seal import Sealer, new_key


@pytest.mark.asyncio(loop_scope="session")
async def test_nenrin_rule_skips_nijika_home_and_reconcile_prompt_never_writes_nenrin(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    env = events.Env(pool=pool, sealer=sealer, settings=settings, today_fn=lambda: date(2026, 11, 26))
    ev = {
        "source": "nenrin",
        "kind": "change",
        "payload": {
            "kind": "created",
            "fact": {
                "id": 9001,
                "project": "箱庭",
                "category": "next",
                "text": "待用户：虹夏自己写下的待办不应绕回推手机",
                "created_by": "nijika-home",
            },
        },
    }
    async with pool.acquire() as c:
        out = await events._nenrin(env, c, ev)
    assert out.status == "ignored" and "自己" in out.note

    prompt = event_coalescer.reconcile_prompt(
        facts=["ref [箱庭/verified] 已完成"],
        open_items=[{"id": 1, "key": "k1", "title": "旧卡"}],
        open_concerns=[],
    )
    assert "retire_fact" not in prompt
    assert "不反向写或关闭年轮" in prompt


@pytest.mark.asyncio(loop_scope="session")
async def test_follow_sync_goal_facts_tracks_version_not_hardcoded_one(pool, clean):
    async with pool.acquire() as c:
        gid = await c.fetchval(
            "INSERT INTO goals(title, status, nenrin_fact, nenrin_version, created_by) VALUES ('目标版本测试', '进行中', 100, 2, 'owner') RETURNING id"
        )
        # 情况 1：created_facts 带有新版本号 3，直接采用
        await follow.sync_goal_facts(
            c,
            [(100, "closed", "changed", 101, datetime.now(timezone.utc))],
            [{"id": 101, "version": 3, "category": "decision", "text": "状态保持", "created_by": "claude"}],
        )
        row1 = await c.fetchrow("SELECT nenrin_fact, nenrin_version FROM goals WHERE id=$1", gid)
        assert row1["nenrin_fact"] == 101 and row1["nenrin_version"] == 3

        # 情况 2：未带 version 时平滑递增为 4，而非重置回 1
        await follow.sync_goal_facts(
            c,
            [(101, "closed", "changed", 102, datetime.now(timezone.utc))],
            [],
        )
        row2 = await c.fetchrow("SELECT nenrin_fact, nenrin_version FROM goals WHERE id=$1", gid)
        assert row2["nenrin_fact"] == 102 and row2["nenrin_version"] == 4


@pytest.mark.asyncio(loop_scope="session")
async def test_nijika_context_injects_nenrin_identity_without_mirrors(pool, clean):
    sealer = Sealer(new_key())

    class _FakeNenrin:
        async def identity(self):
            return [{"id": 975, "text": "视觉偏好：干净日系动画风格、大色块、留白充足", "evidence_date": "2026-10-31"}]

    brain = SimpleNamespace(
        now_fn=lambda: datetime(2026, 11, 26, 12, tzinfo=timezone.utc),
        today_fn=lambda: date(2026, 11, 26),
        settings=SimpleNamespace(timezone="Asia/Tokyo"),
    )
    st = SimpleNamespace(pool=pool, sealer=sealer, brain=brain, settings=brain.settings, nenrin=_FakeNenrin())
    out = await nijika_mcp.nijika_context_op(
        st,
        Principal("key", "her", frozenset({"read", "sealed", "nijika"})),
        sections="notes",
    )
    assert "nenrin_profile_mirrors" not in out
    assert out["nenrin_identity"] == [{"id": 975, "text": "视觉偏好：干净日系动画风格、大色块、留白充足", "evidence_date": "2026-10-31"}]
    assert "receipt" not in insight.MAIL_KINDS and "shipping" not in insight.MAIL_KINDS
    assert insight.REFRESH_EVERY.days == 7
