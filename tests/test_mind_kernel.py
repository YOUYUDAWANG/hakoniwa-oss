"""助手主体心智内核：感知蒸馏、concern 种子、召回、暂停与写回。"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from hakoniwa import heart, sense_distill
from hakoniwa.auth import Principal
from hakoniwa.seal import Sealer


@pytest.fixture
def sealer(settings) -> Sealer:
    return Sealer(settings.seal_key.get_secret_value())


def test_utilization_audit_matrix():
    audit = sense_distill.utilization_audit()
    assert audit["ok"]
    domains = {row["domain"] for row in audit["matrix"]}
    assert {"health", "journal_history", "mail", "qq", "recordings", "computer_aw", "phone_screen", "places_gps"} <= domains
    assert any("sealed" in c for c in audit["constraints"])


@pytest.mark.asyncio(loop_scope="session")
async def test_life_health_seed_and_pause(pool, sealer):
    today = date(2026, 11, 14)
    now = datetime(2026, 11, 14, 10, 0, tzinfo=timezone.utc)
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO health_metrics(kind, value, unit, on_date, created_by, source) VALUES ('睡眠', 4.2, '小时', $1, 'test', 'test')",
            today,
        )

    async with pool.acquire() as conn:
        pack = await sense_distill.life_candidates(conn, sealer, today, now)
    assert "life" in pack
    # W3-3：不再用硬编码阈值生成伪生活关切（如 life:sleep:*），只保留结构化邮件待办，并放宽召回上限
    assert pack["life"] == []
    assert sense_distill.PER_DOMAIN == 10 and sense_distill.RECALL_BODY_CHARS == 1000

    async with pool.acquire() as conn:
        cid = await heart.add(conn, sealer, "life", "life:test:pause", "测试关注暂停", "why", 2.0)
        assert cid is not None
        paused = await heart.set_paused(conn, sealer, cid, "", True, now, note="先别推进")
        assert paused["status"] == "paused"
        assert await heart.is_concern_paused(conn, "life:test:pause")
        resumed = await heart.set_paused(conn, sealer, None, "life:test:pause", False, now)
        assert resumed["status"] == "open"


@pytest.mark.asyncio(loop_scope="session")
async def test_apply_verify_writeback(pool, sealer):
    now = datetime(2026, 11, 14, 12, 0, tzinfo=timezone.utc)
    async with pool.acquire() as conn:
        cid = await heart.add(conn, sealer, "self", "self:verify-loop", "核验写回", "user_confirmed 测试", 2.0)
        assert cid
        updated = await sense_distill.apply_verify_to_concern(
            conn, sealer, concern_key="self:verify-loop", outcome="failed",
            summary="没修好", evidence="测例", item_id=99, now=now,
        )
        assert updated is not None
        assert updated["status"] == "open"
        assert "99" in (updated.get("view") or "") or "failed" in (updated.get("view") or "")


@pytest.mark.asyncio(loop_scope="session")
async def test_recall_journal(pool, sealer):
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO journal(on_date, mood, body, created_by, source) VALUES ($1, 3, $2, 'test', 'test')",
            date(2021, 9, 1),
            sealer.seal("自己做一个角色、让她活起来、未来的虚拟世界"),
        )
        out = await sense_distill.recall(conn, sealer, query="角色", domains=["journal"], limit=5)
    assert out["ok"]
    assert out["hit_count"] >= 1
    assert out["hits"][0]["domain"] == "journal"
    assert out["hits"][0]["trust"] == "user_confirmed"


@pytest.mark.asyncio(loop_scope="session")
async def test_dispatch_paused_concern_blocked(pool, sealer, monkeypatch):
    from hakoniwa import nijika_mcp

    now = datetime(2026, 11, 14, 9, 0, tzinfo=timezone.utc)
    async with pool.acquire() as conn:
        await heart.add(conn, sealer, "self", "self:paused-dispatch", "暂停中的事", "why", 2.0)
        await heart.set_paused(conn, sealer, None, "self:paused-dispatch", True, now)

    st = SimpleNamespace(
        pool=pool,
        sealer=sealer,
        brain=SimpleNamespace(today_fn=lambda: date(2026, 11, 14), now_fn=lambda: now),
    )
    who = Principal(kind="key", name="nijika-home", scopes=frozenset({"read", "write", "sealed", "mail", "nijika"}), via="test")
    out = await nijika_mcp.nijika_dispatch_op(
        st, who, op="dispatch", project="箱庭", task="不该发出", concern_key="self:paused-dispatch",
    )
    assert out["ok"] is False
    assert "暂停" in out["error"]


@pytest.mark.asyncio(loop_scope="session")
async def test_intent_next_and_lesson_outcomes(pool, sealer):
    from hakoniwa import nijika_mcp

    now = datetime(2026, 11, 14, 9, 0, tzinfo=timezone.utc)
    async with pool.acquire() as conn:
        await heart.add(conn, sealer, "self", "self:intent", "意图下一步", "why", 2.0)
        await conn.execute(
            """INSERT INTO lesson_outcomes(lesson_key, item_id, project, outcome, note)
               VALUES ('lesson:exec:test', NULL, '箱庭', 'failed', '第一次失败')"""
        )

    st = SimpleNamespace(
        pool=pool,
        sealer=sealer,
        brain=SimpleNamespace(today_fn=lambda: date(2026, 11, 14), now_fn=lambda: now),
    )
    who = Principal(kind="key", name="nijika-home", scopes=frozenset({"read", "write", "sealed", "mail", "nijika"}), via="test")
    nxt = await nijika_mcp.nijika_dispatch_op(st, who, op="intent_next", concern_key="self:intent")
    assert nxt["ok"]
    assert "intent" in nxt and nxt["concern_key"] == "self:intent"
    lessons = await nijika_mcp.nijika_dispatch_op(st, who, op="lesson_outcomes", lesson_key="lesson:exec:test")
    assert lessons["ok"]
    assert lessons["outcomes"][0]["outcome"] == "failed"


@pytest.mark.asyncio(loop_scope="session")
async def test_context_includes_pursuing_and_mail_block(pool, sealer, monkeypatch):
    from hakoniwa import nijika_mcp

    now = datetime(2026, 11, 14, 11, 0, tzinfo=timezone.utc)
    async with pool.acquire() as conn:
        await heart.add(conn, sealer, "self", "self:ctx-pursue", "上下文追逐", "why", 3.0)

    st = SimpleNamespace(
        pool=pool,
        sealer=sealer,
        settings=SimpleNamespace(timezone="Asia/Tokyo", insight_url=""),
        brain=SimpleNamespace(
            today_fn=lambda: date(2026, 11, 14),
            now_fn=lambda: now,
            settings=SimpleNamespace(timezone="Asia/Tokyo", insight_url=""),
        ),
    )
    who = Principal(kind="key", name="nijika-home", scopes=frozenset({"read", "write", "sealed", "mail", "nijika"}), via="test")
    out = await nijika_mcp.nijika_context_op(st, who, scope="full")
    assert out["ok"]
    assert "pursuing" in out
    assert "mail_todos" in out
    assert "qq_said_digest" in out
    assert "context_contract" in out
    assert "recall_hint" in out
    keys = [c["key"] for c in out["pursuing"]] if isinstance(out["pursuing"], list) else []
    assert "self:ctx-pursue" in keys


@pytest.mark.asyncio(loop_scope="session")
async def test_life_continuity_e2e_concern_survives_reread(pool, sealer):
    """生活线端到端（程序级）：感知种子 → 挂 concern → 派活关联 → 核验写回 → 再读 pursuing 仍接得上。"""
    from hakoniwa import nijika_mcp
    from hakoniwa import confirm_cards as butler_items

    today = date(2026, 11, 14)
    now = datetime(2026, 11, 14, 15, 0, tzinfo=timezone.utc)
    ckey = "life:sleep:e2e-continuity"
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO health_metrics(kind, value, unit, on_date, created_by, source) VALUES ('睡眠', 4.0, '小时', $1, 'test', 'test')",
            today,
        )
        # 蒸馏出候选（可选）；连续性验收以持久 concern + 写回为准
        await sense_distill.life_candidates(conn, sealer, today, now)
        cid = await heart.add(
            conn, sealer, "life", ckey, "睡眠偏短：端到端",
            "user_confirmed 健康汇总：睡眠 4.0小时。证据 ref=health:睡眠:e2e", 2.5,
        )
        assert cid
        iid = await butler_items.create(
            conn, sealer, run_id=None, key=f"dispatch:e2e-{cid}", mode="done", kind="派活",
            title="跟进睡眠", why="测试", action={"type": "none", "concern_key": ckey},
            status="accepted", concern_key=ckey,
        )
        await sense_distill.apply_verify_to_concern(
            conn, sealer, concern_key=ckey, outcome="failed", summary="还没改善",
            evidence="e2e", item_id=iid, now=now,
        )

    # 「重启」：新连接再读，不靠进程内摘要
    st = SimpleNamespace(
        pool=pool,
        sealer=sealer,
        settings=SimpleNamespace(timezone="Asia/Tokyo", insight_url=""),
        brain=SimpleNamespace(
            today_fn=lambda: today,
            now_fn=lambda: now + timedelta(hours=3),
            settings=SimpleNamespace(timezone="Asia/Tokyo", insight_url=""),
        ),
    )
    who = Principal(kind="key", name="nijika-home", scopes=frozenset({"read", "write", "sealed", "mail", "nijika"}), via="test")
    ctx = await nijika_mcp.nijika_context_op(st, who, scope="full")
    pursuing = ctx["pursuing"]
    assert isinstance(pursuing, list)
    hit = next(c for c in pursuing if c["key"] == ckey)
    assert "failed" in (hit.get("view") or "") or hit.get("waiting_for")
    assert any(x["id"] == iid for x in hit.get("linked_items") or [])
    nxt = await nijika_mcp.nijika_dispatch_op(st, who, op="intent_next", concern_key=ckey, item_id=iid)
    assert nxt["ok"] and nxt["concern_key"] == ckey and "intent" in nxt


def test_summarize_bg_turn_includes_concern_ref():
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parents[1] / "deploy" / "agent_host_15" / "nijika_hermes_daemon.py"
    spec = importlib.util.spec_from_file_location("nijika_hermes_daemon", path)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    line = mod.summarize_bg_turn(
        kind="hand_callback",
        job="hands",
        reply="已经核对过了",
        tool_calls=[],
        context={"concern_key": "life:sleep:2026-11-14", "item_id": 42},
    )
    assert "concern:life:sleep:2026-11-14" in line
    assert "item:42" in line


def _daemon_mod():
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parents[1] / "deploy" / "agent_host_15" / "nijika_hermes_daemon.py"
    spec = importlib.util.spec_from_file_location("nijika_hermes_daemon_handoff", path)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


def test_bg_handoff_says_where_the_result_is_so_chat_reads_it_instead_of_guessing():
    """回归 2026-11-14 场贩清单：凌晨 01:30 自由时间对着官方页补全了七件清单、写进 ~/bring 和笔记，
    交给前台的只有 130 字「写进早上带给你的话里」；02:34 他问清单对不对，前台对着截图重猜。"""
    mod = _daemon_mod()
    reply = ("今晚这件做完了。中午那场场贩的七件清单，我按官方图把被圈挡住的名字补全了，写进早上带给你的话里。"
             "七件合计两万四千日元，只收现金和信用卡。顺手订正了一件我自己看错的：亚版混沌战士是两张，不是一张。"
             "你下午点过做完的是其中一张，晚上买家又留了言；另一张是昨晚九点才付款的。另外新成交一张亚洲版融合命运蓝秘。")
    calls = [
        {"tool": "browser_exec", "args": {"code": "new_tab(...)"}, "ok": True},
        {"tool": "write_file", "args": {"path": mod._HOME_PREFIX + "bring/2026-11-14.md", "content": "…"}, "ok": True},   # 她那台机器上的家目录
        {"tool": "mcp__alife__hakoniwa_nijika_note", "args": {"op": "set", "key": "free:2026-11-14", "body": "…"}, "ok": True},
        {"tool": "mcp__alife__hakoniwa_nijika_note", "args": {"op": "list"}, "ok": True},
        {"tool": "write_file", "args": {"path": "~/notebook/x.md"}, "ok": False},
    ]
    line = mod.summarize_bg_turn(kind="free_time", job="free_time", reply=reply, tool_calls=calls)
    assert "写下：~/bring/2026-11-14.md、笔记 free:2026-11-14" in line
    assert "notebook/x.md" not in line                       # 没写成的不算
    assert "两张，不是一张" in line                            # 自由时间的结论多留一些，不在清单那句就截断
    short = mod.summarize_bg_turn(kind="hand_callback", job="hands", reply=reply, tool_calls=[])
    assert len(short) < len(line) and "写下" not in short


def test_chat_rule_tells_her_to_read_bg_results_open_the_given_page_and_look_at_the_ui():
    mod = _daemon_mod()
    prompt = mod.format_turn_prompt(kind="user_chat", job="ask", prompt="清单是不是错的", context={})
    # Wave A 已将 1050 字微操墙精简为短实操备忘，仍保留工具查清、next_look、mail_draft 与安全底线
    assert "【会话实操备忘】" in prompt and "hakoniwa_nijika_concern" in prompt and "mail_draft" in prompt
    assert "【会话实操备忘】" not in mod.format_turn_prompt(kind="free_time", job="free_time", prompt="x", context={})
