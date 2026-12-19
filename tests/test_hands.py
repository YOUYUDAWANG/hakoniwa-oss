"""能力表（2026-11-08 用户：虹夏是所有资源的统一入口，能主动去用，只有敏感的事要批准）。
等级由能力表定、程序卡：auto 的方式虹夏能直接派（每天有上限），ask 的只能建议；没接好的不能派；手交回的报告挂回那件派活上等核验。"""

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
        assert not hs["t3-wsl"]["enabled"] and hs["t3-wsl"]["modes"][0]["mode"] == "worktree_dev"
        assert "kettu-studio" in hs["t3-wsl"]["note"]
        assert {m["mode"]: m["level"] for m in hs["cursor"]["modes"]} == {"edit": "ask"}
        assert not hs["claude-code"]["enabled"] and "登录" in hs["claude-code"]["note"]
        _, m, why = await hands.mode_of(c, "grok-build", "deploy")
        assert m is None and "kettu-studio" in why
        await c.execute("""INSERT INTO hands(id, name, kind, modes) VALUES ('test-hand', '试', 'agent', '[{"mode": "x", "hub": "h"}]')""")
        try:   # 没写等级的一律当敏感
            _, m, _ = await hands.mode_of(c, "test-hand", "x")
            assert m["level"] == "ask"
        finally:
            await c.execute("DELETE FROM hands WHERE id='test-hand'")


@pytest.mark.asyncio(loop_scope="session")
async def test_codex_hand_no_longer_takes_read_only_review_or_check(pool, clean, settings):
    """2026-11-15 回归：只读评审、Mac 临时验证落到 Codex 就是用用户的 GPT 额度。需求：「也换掉」。
    Codex 这只手只留写代码的接单线；评审和核对由别的手接。"""
    async with pool.acquire() as c:
        hs = {h["id"]: h for h in await hands.all_hands(c)}
        codex_modes = {m["mode"] for m in hs["codex"]["modes"]}
        assert "review" not in codex_modes and "check" not in codex_modes
        assert {"worktree_dev", "worktree_revise"} <= codex_modes
        assert any(m["mode"] == "review" for h in ("agy", "grok-build") for m in hs[h]["modes"])
        assert any(m["mode"] == "check" for m in hs["cursor-oci"]["modes"])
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
            "grok-build", "cursor", "cursor-oci", "agy", "claude-code",
            "codex", "dsh", "macmini-shop", "colab", "mika", "t3-wsl",
        }
        assert all(len(h["modes"]) >= 1 for h in hs.values())
        assert hs["macmini-shop"]["kind"] == "service" and hs["macmini-shop"]["enabled"]
        assert {m["mode"]: m["level"] for m in hs["macmini-shop"]["modes"]} == {"check": "auto", "mutate": "ask"}
        assert not hs["t3-wsl"]["enabled"] and {m["mode"]: m["level"] for m in hs["t3-wsl"]["modes"]} == {
            "worktree_dev": "auto", "worktree_revise": "auto", "troubleshoot": "auto",
            "check": "auto", "answer": "auto", "review": "auto", "research": "auto", "edit": "ask",
        }
        assert hs["colab"]["enabled"] and {m["mode"]: m["level"] for m in hs["colab"]["modes"]} == {"check": "auto", "compute": "ask"}
        assert not hs["mika"]["enabled"] and {m["mode"]: m["level"] for m in hs["mika"]["modes"]} == {"check": "auto", "operate": "ask"}
        assert not hs["claude-code"]["enabled"]
        assert not hs["cursor"]["enabled"] and not hs["dsh"]["enabled"]
        assert {hid for hid, h in hs.items() if h["enabled"]} == {"colab", "macmini-shop"}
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
            key="dispatch:macmini-check",
            mode="done",
            kind="派活",
            title="巡检 Mac mini 煤炉管家",
            why="",
            action={"type": "dispatch", "project": "人生", "to": "macmini-shop", "mode": "check", "task": "查状态"},
            status="accepted",
            exec_={"hand": "macmini-shop", "mode": "check", "event_id": "dispatch-mm-1", "state": "sent"},
        )
        await items.attach_verify_spec(
            c,
            iid,
            [{"type": "sql_scalar", "name": "shop_enabled", "sql": "SELECT count(*) FROM hands WHERE id='macmini-shop' AND enabled=true", "op": "eq", "expected": 1}],
        )
        got = await hands.save_report(c, brain.sealer, "dispatch-mm-1", "结论：煤炉管家在线。", "macmini-shop", "check")
        assert got == iid
        it = await items.get(c, brain.sealer, iid, TODAY)
        assert it["status"] == "done"
        assert it["exec"]["state"] == "done" and it["exec"]["verified_by"] == "program"
        assert it["exec"]["verify_detail"]["ok"] is True
        assert await items.inflight(c, brain.sealer, TODAY) == []
        # 本人仍保留最终改判权
        overridden = await items.verify_dispatch(c, brain.env(), iid, "failed", "抽查发现队列其实卡住了", OWNER)
        assert overridden["status"] == "accepted" and overridden["exec"]["state"] == "failed" and overridden["exec"]["verified_by"] == OWNER.actor


def test_hands_quota_row_marks_stale_auto_source_honestly():
    from datetime import datetime, timedelta, timezone
    from hakoniwa.quota_unified import hands_quota_row

    now = datetime(2026, 12, 19, 1, 0, tzinfo=timezone.utc)
    base_item = {
        "name": "acct3 · ch…@gmail.com",
        "remaining": 4835.08,
        "unit": "CU",
        "status": "ok",
        "auto": True,
        "auto_source": "colab",
        "checked_at": (now - timedelta(days=3)).isoformat(),
    }
    stale_runs = {"colab": {"ok": True, "collected_at": (now - timedelta(days=3)).isoformat()}}
    stale_row = hands_quota_row(base_item, stale_runs, now)
    assert stale_row["status"] == "stale"
    assert stale_row["remaining"] is None
    assert stale_row["stale"] is True

    fresh_runs = {"colab": {"ok": True, "collected_at": (now - timedelta(minutes=10)).isoformat()}}
    fresh_row = hands_quota_row(base_item, fresh_runs, now)
    assert fresh_row["status"] == "ok"
    assert fresh_row["remaining"] == 4835.08
    assert "stale" not in fresh_row

    err_runs = {"colab": {"ok": False, "collected_at": (now - timedelta(minutes=5)).isoformat()}}
    err_row = hands_quota_row(base_item, err_runs, now)
    assert err_row["status"] == "sync_error"
    assert err_row["remaining"] is None
    assert err_row["stale"] is True


@pytest.mark.asyncio(loop_scope="session")
async def test_retired_wsl_ids_do_not_enter_wsl_and_history_stays_readable(pool, clean, settings):
    """旧 id / 别名不能发出 WSL 中台事件；Colab 与煤炉仍可派；旧报告仍能读回。"""
    from hakoniwa import card_actions as actions

    hub = FakeHub()
    brain, _ = await make_brain(pool, settings, FakeLLM(), hub=hub)
    retired = (
        ("t3", "worktree_dev"),
        ("t3-wsl", "check"),
        ("t3-wsl", "troubleshoot"),
        ("codex", "worktree_dev"),
        ("grok-build", "research"),
        ("agy", "answer"),
        ("cursor-oci", "edit"),
    )
    async with pool.acquire() as conn:
        for hand, mode in retired:
            _hand, picked, why = await hands.mode_of(conn, hand, mode)
            assert picked is None and "kettu-studio" in why
            assert "worktree-dev" not in why and "t3-check" not in why
            with pytest.raises(actions.ActionError, match="kettu-studio"):
                await actions.execute(
                    conn, brain.env(),
                    {"type": "dispatch", "project": "箱庭", "task": "不要进旧机", "to": hand, "mode": mode, "done_when": "不该发出"},
                    actions.BUTLER, ref=f"retired-{hand}-{mode}",
                )
        assert hub.posts("/v1/events") == []

        for hand, mode, hub_name in (
            ("colab", "check", "colab-check"),
            ("macmini-shop", "check", "macmini-shop-check"),
        ):
            _hand, picked, why = await hands.mode_of(conn, hand, mode)
            assert picked and picked["hub"] == hub_name and not why
            await actions.execute(
                conn, brain.env(),
                {"type": "dispatch", "project": "箱庭", "task": f"只读巡检 {hand}", "to": hand, "mode": mode},
                actions.BUTLER, ref=f"live-{hand}",
            )
        sent = [body["type"] for _m, _p, body in hub.calls if _p == "/v1/events"]
        assert sent == ["butler.dispatch.colab-check", "butler.dispatch.macmini-shop-check"]

        iid = await items.create(
            conn, brain.sealer, run_id=None, key="dispatch:old-wsl-report", mode="done", kind="派活",
            title="旧 WSL 巡检", why="",
            action={"type": "dispatch", "project": "箱庭", "to": "t3-wsl", "mode": "check", "task": "历史巡检"},
            status="accepted",
            exec_={"hand": "t3-wsl", "mode": "check", "event_id": "dispatch-old-wsl", "state": "sent"},
        )
        assert await hands.save_report(conn, brain.sealer, "dispatch-old-wsl", "结论：旧巡检报告仍可读取。", "t3-wsl", "check") == iid
        got = await hands.reports(conn, brain.sealer, item_id=iid, full=True)
        assert got and got[0]["hand"] == "t3-wsl" and "旧巡检报告仍可读取" in got[0]["text"]


@pytest.mark.asyncio(loop_scope="session")
async def test_retired_wsl_probe_does_not_call_the_old_machine(pool, clean):
    calls: list[list[str]] = []

    async def runner(argv, timeout=10.0):
        calls.append(list(argv))
        return 0, "t3_wsl_ready", ""

    async with pool.acquire() as conn:
        for hid in ("t3-wsl", "grok-build"):
            host_ok, auth_ok, detail = await hands._probe_single_hand_auth(hid, conn, False, runner)
            assert host_ok is False and auth_ok is False and "退役" in detail
    assert calls == []

