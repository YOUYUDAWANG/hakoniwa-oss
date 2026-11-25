"""能力表（2026-11-08 用户：助手是所有资源的统一入口，能主动去用，只有敏感的事要批准）。
等级由能力表定、程序卡：auto 的方式助手能直接派（每天有上限），ask 的只能建议；没接好的不能派；手交回的报告挂回那件派活上等核验。"""

from __future__ import annotations

import json

import pytest

from hakoniwa import hands
from hakoniwa import confirm_cards as items

from fakes import FakeHub, CARD, ASK
from test_butler import OWNER, TODAY, FakeLLM, make_brain

RESEARCH = {"type": "dispatch", "project": "人生", "task": "调研 Colab 上最省 CU 的跑法", "to": "grok-build", "mode": "research",
            "done_when": "给出三种做法和各自大概要多少 CU"}


@pytest.mark.asyncio(loop_scope="session")
async def test_seeded_hands_and_levels(pool, clean, settings):
    async with pool.acquire() as c:
        hs = {h["id"]: h for h in await hands.all_hands(c)}
        assert not hs["grok-build"]["enabled"] and {m["mode"]: m["level"] for m in hs["grok-build"]["modes"]} == {"research": "auto", "review": "auto"}
        assert hs["t3-agent_host_15"]["enabled"] and hs["t3-agent_host_15"]["modes"][0]["mode"] == "worktree_dev"
        assert {m["mode"]: m["level"] for m in hs["cursor"]["modes"]} == {"edit": "ask"}
        assert not hs["claude-code"]["enabled"] and "登录" in hs["claude-code"]["note"]
        _, m, why = await hands.mode_of(c, "grok-build", "deploy")
        assert m is None and "research" in why
        await c.execute("""INSERT INTO hands(id, name, kind, modes) VALUES ('test-hand', '试', 'agent', '[{"mode": "x", "hub": "h"}]')""")
        try:   # 没写等级的一律当敏感
            _, m, _ = await hands.mode_of(c, "test-hand", "x")
            assert m["level"] == "ask"
        finally:
            await c.execute("DELETE FROM hands WHERE id='test-hand'")


@pytest.mark.asyncio(loop_scope="session")
async def test_codex_hand_no_longer_takes_read_only_review_or_check(pool, clean, settings):
    """2026-11-15 回归：只读评审、Mac 临时验证落到 Codex 就是用用户的 GPT 额度。需求说明：「也换掉」。
    Codex 这只手只留写代码的接单线；评审和核对由别的手接。"""
    async with pool.acquire() as c:
        hs = {h["id"]: h for h in await hands.all_hands(c)}
        codex_modes = {m["mode"] for m in hs["codex"]["modes"]}
        assert "review" not in codex_modes and "check" not in codex_modes
        assert {"worktree_dev", "worktree_revise"} <= codex_modes
        assert any(m["mode"] == "review" for h in ("agy", "grok-build") for m in hs[h]["modes"])
        assert any(m["mode"] == "check" for m in hs["cursor-cloud_server"]["modes"])
        _, m, _why = await hands.mode_of(c, "codex", "review")
        assert m is None


def test_hands_job_runs_twice_a_day():
    from datetime import datetime
    from hakoniwa import chat_bridge_runtime as jobs
    from hakoniwa.brain import schedule
    assert "hands" in jobs.SCHEDULED
    at = lambda h: datetime(2026, 11, 9, h, 30)   # noqa: E731
    assert [schedule.slot("hands", at(h)) for h in (9, 11, 14, 16, 21)] == [None, "2026-11-09-am", None, "2026-11-09-pm", None]


@pytest.mark.asyncio(loop_scope="session")
async def test_migration_047_registers_macmini_shop_and_completes_all_10_modes(pool, clean, settings):
    async with pool.acquire() as c:
        hs = {h["id"]: h for h in await hands.all_hands(c)}
        assert set(hs) == {
            "grok-build", "cursor", "cursor-cloud_server", "agy", "claude-code",
            "codex", "dsh", "workstation_4-shop", "colab", "mika", "t3-agent_host_15",
        }
        assert all(len(h["modes"]) >= 1 for h in hs.values())
        assert hs["workstation_4-shop"]["kind"] == "service" and hs["workstation_4-shop"]["enabled"]
        assert {m["mode"]: m["level"] for m in hs["workstation_4-shop"]["modes"]} == {"check": "auto", "mutate": "ask"}
        assert hs["t3-agent_host_15"]["enabled"] and {m["mode"]: m["level"] for m in hs["t3-agent_host_15"]["modes"]} == {
            "worktree_dev": "auto", "worktree_revise": "auto", "troubleshoot": "auto",
            "check": "auto", "answer": "auto", "review": "auto", "research": "auto", "edit": "ask",
        }
        assert hs["colab"]["enabled"] and {m["mode"]: m["level"] for m in hs["colab"]["modes"]} == {"check": "auto", "compute": "ask"}
        assert not hs["mika"]["enabled"] and {m["mode"]: m["level"] for m in hs["mika"]["modes"]} == {"check": "auto", "operate": "ask"}
        assert not hs["claude-code"]["enabled"]
        assert not hs["cursor"]["enabled"] and not hs["dsh"]["enabled"]
        assert {hid for hid, h in hs.items() if h["enabled"]} == {"t3-agent_host_15", "colab", "workstation_4-shop"}
        # 第三道闸：即便原始 JSON 误把写模式标成 auto，_modes 也会强制收紧为 ask，validate_hand_modes 也会揪出违规
        forced = hands._modes('[{"mode": "edit", "hub": "x", "level": "auto"}]')
        assert forced[0]["level"] == "ask"
        ok, errs = hands.validate_hand_modes('[{"mode": "mutate", "hub": "x", "level": "auto"}]')
        assert not ok and errs


@pytest.mark.asyncio(loop_scope="session")
async def test_save_report_with_verify_spec_auto_closes_dispatch_and_owner_can_still_override(pool, clean, settings):
    brain, _ = await make_brain(pool, settings, FakeLLM())
    async with pool.acquire() as c:
        iid = await items.create(
            c,
            brain.sealer,
            run_id=None,
            key="dispatch:workstation_4-check",
            mode="done",
            kind="派活",
            title="巡检 workstation_3 煤炉管家",
            why="",
            action={"type": "dispatch", "project": "人生", "to": "workstation_4-shop", "mode": "check", "task": "查状态"},
            status="accepted",
            exec_={"hand": "workstation_4-shop", "mode": "check", "event_id": "dispatch-mm-1", "state": "sent"},
        )
        await items.attach_verify_spec(
            c,
            iid,
            [{"type": "sql_scalar", "name": "shop_enabled", "sql": "SELECT count(*) FROM hands WHERE id='workstation_4-shop' AND enabled=true", "op": "eq", "expected": 1}],
        )
        got = await hands.save_report(c, brain.sealer, "dispatch-mm-1", "结论：煤炉管家在线。", "workstation_4-shop", "check")
        assert got == iid
        it = await items.get(c, brain.sealer, iid, TODAY)
        assert it["status"] == "done"
        assert it["exec"]["state"] == "done" and it["exec"]["verified_by"] == "program"
        assert it["exec"]["verify_detail"]["ok"] is True
        assert await items.inflight(c, brain.sealer, TODAY) == []
        # 本人仍保留最终改判权
        overridden = await items.verify_dispatch(c, brain.env(), iid, "failed", "抽查发现队列其实卡住了", OWNER)
        assert overridden["status"] == "accepted" and overridden["exec"]["state"] == "failed" and overridden["exec"]["verified_by"] == OWNER.actor
