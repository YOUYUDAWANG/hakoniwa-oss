"""Wave B 回归测试：拆除业务域核心死锁与跨模块左右脑互搏，守住不可逆物理安全底线。"""
from __future__ import annotations

from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

import pytest

from types import SimpleNamespace

from hakoniwa import (
    action_lifecycle,
    attention,
    card_actions,
    confirm_cards,
    daytalk,
    desk_kit,
    living_desk,
    music_bring,
    music_control,
    nijika_bridge,
    nijika_mcp,
    offers,
    portrait,
    review_hub,
    sanctuary,
    space_control,
    t3_dispatch,
)
from hakoniwa.auth import Principal
from hakoniwa.seal import Sealer, new_key


def test_card_actions_direct_allowed_only_guards_physical_boundaries():
    # 物理安全底线：邀请码仍必须走 suggest
    assert card_actions.direct_allowed({"type": "invite"}, said=True) is not None
    # 可逆本地记录、日程、例行、非敏感交付操作、目标均直接放行
    assert card_actions.direct_allowed({"type": "add", "collection": "goals", "data": {"title": "学日语"}}, said=False) is None
    assert card_actions.direct_allowed({"type": "schedule_add", "title": "组会", "date": "2026-11-24"}, said=False) is None
    assert card_actions.direct_allowed({"type": "routine_add", "title": "喝水", "times": ["10:00"], "weekdays": None, "prompt": "喝水"}, said=False) is None
    assert card_actions.direct_allowed({"type": "dev_revise", "deliverable_id": 1, "feedback": "再改下"}, said=False) is None
    assert card_actions.direct_allowed({"type": "dev_discard", "deliverable_id": 1}, said=False) is None
    assert card_actions.direct_allowed({"type": "close_nexts", "items": [{"id": 1, "version": 1, "outcome": "drop", "text": "不用做"}]}, said=False) is None
    # 日程不再硬拒 remind / rrule 字段
    parsed = card_actions.parse({"type": "schedule_add", "title": "早会", "date": "2026-11-24", "remind": "15m", "rrule": "FREQ=WEEKLY"})
    assert parsed["type"] == "schedule_add" and parsed["title"] == "早会"
    # close_nexts 不再被正则文案警察误杀
    cn = card_actions.parse({"type": "close_nexts", "items": [{"id": 1, "version": 1, "outcome": "done", "text": "已核实部分完成项并收尾"}]})
    assert cn["items"][0]["outcome"] == "done"


def test_living_desk_no_word_eating_and_curated_cards_sliced():
    raw = "排查 mercari_sync 与 ref（2026/11/23）"
    assert living_desk.sanitize_plain_text(raw) == raw
    assert living_desk._scrub_thought_field(raw) == raw
    manifest = {
        "lead_compass": {"title": "检查 mercari_sync ref"},
        "curated_cards": [{"title": f"卡片 {i}"} for i in range(5)],
    }
    norm = living_desk._normalize_manifest(manifest, strict_plain=True)
    assert len(norm["curated_cards"]) == living_desk.MAX_CURATED_CARDS
    assert "mercari_sync" in norm["lead_compass"]["title"]


def test_offers_and_music_control_no_truncation_clash_or_double_confirm():
    long_line = "这是一段超过两百字但依然自然的听歌陪伴发言：" + ("旋律里的鼓点特别干净利落，" * 18)
    o = offers.offer("music.about", long_line, [{"label": "换个轻快方向", "action": "music.steer", "arg": "雨夜吉他摇滚氛围"}], ("music.steer",))
    assert len(o["line"]) > 200
    assert "finance.change_category" not in offers.CONFIRM_REQUIRED
    assert "goal.defer_target" not in offers.CONFIRM_REQUIRED
    song = music_control.player_song({"id": "s1", "title": "青空", "why": "理由" * 60})
    assert song is not None and len(song["why"]) == 120


def test_action_lifecycle_no_regex_evidence_gate():
    assert action_lifecycle.infer_evidence_class("我亲自测完了，结果很顺") == "self_report"
    assert action_lifecycle.infer_evidence_class("我亲自测完了，结果很顺", has_external_proof=True) == "external_state"
    assert action_lifecycle.refuse_done_without_world_evidence("done", "tool_ok") is None
    assert action_lifecycle.verify_phase(
        {"type": "dispatch"}, "done", {"state": "done", "verified_by": "butler", "has_receipt": False}
    ) == "success"


@pytest.mark.asyncio(loop_scope="session")
async def test_desk_kit_auto_demotes_previous_desk_widget(pool, clean):
    async with pool.acquire() as conn:
        c1 = await sanctuary.create_creation(
            conn, slug="w1", kind="mini_tool", title="清单1", placement="desk",
            widget_type="checklist", widget_spec={"title": "清单1", "items": [{"id": "a", "label": "事项1", "done": False}]},
        )
        c2 = await sanctuary.create_creation(
            conn, slug="w2", kind="mini_tool", title="倒计时", placement="desk",
            widget_type="countdown", widget_spec={"title": "截稿", "seconds": 90},
        )
        p1 = await conn.fetchval("SELECT placement FROM sanctuary_creations WHERE id=$1", c1["id"])
        p2 = await conn.fetchval("SELECT placement FROM sanctuary_creations WHERE id=$1", c2["id"])
    assert p1 == "library" and p2 == "desk"


@pytest.mark.asyncio(loop_scope="session")
async def test_daytalk_optional_quote_and_remove_undo_and_edited_guard(pool, clean):
    sealer = Sealer(new_key())
    tz = ZoneInfo("Asia/Tokyo")
    d = date(2026, 11, 23)
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO butler_runs(job, trigger, model, status, input, started_at) VALUES ('ask', 'owner', 'hermes', 'done', $1, $2)",
            sealer.seal("今天调试完箱庭感觉顺多了"), datetime(2026, 11, 23, 12, 0, tzinfo=tz),
        )
        # 1) 不传 quotes 或传转述引文都正常收，不再 Levenshtein 硬拒
        res = await daytalk.save_talk_diary(
            conn, sealer, on_date=d, tz=tz, quotes=["转述：今天调完感觉顺了很多"], body="今天把箱庭的旧枷锁拆了一大半，轻松很多。",
        )
        assert res["ok"] is True, res
        undo_raw = await conn.fetchval("SELECT undo FROM butler_items WHERE id=$1", res["item"])
        assert '"type": "remove"' in sealer.open(undo_raw)


@pytest.mark.asyncio(loop_scope="session")
async def test_space_control_sequential_push_and_no_revision_self_destruct(pool, clean):
    sid = "11111111-2222-3333-4444-555555555555"
    async with pool.acquire() as conn:
        await space_control.heartbeat(conn, sid, "owner", "cinema", {"revision": 1}, True)
        r1 = await space_control.push(conn, "cinema", "play", {}, owner="owner")
        r2 = await space_control.push(conn, "cinema", "seek", {"seconds": 600}, owner="owner")
        assert r1["queued"] and r2["queued"]
        # revision 变化后，两条指令都不自毁，按顺序逐条送出
        batch1 = await space_control.heartbeat(conn, sid, "owner", "cinema", {"revision": 5}, True)
        assert len(batch1) == 1 and batch1[0]["action"] == "play"
        await space_control.acknowledge(conn, sid, "owner", batch1[0]["id"], {"status": "applied", "revision": 6})
        batch2 = await space_control.heartbeat(conn, sid, "owner", "cinema", {"revision": 7}, True)
        assert len(batch2) == 1 and batch2[0]["action"] == "seek"


@pytest.mark.asyncio(loop_scope="session")
async def test_music_bring_confirmed_bypasses_gates_and_retries_failed(pool, clean):
    class FakeOnline:
        def __init__(self):
            self.calls = []
        async def ingest(self, ref, labels=None):
            self.calls.append(ref)
            return {"status": "queued"}

    d = date(2026, 11, 23)
    lib = music_bring.Library([])
    online = FakeOnline()
    async with pool.acquire() as conn:
        # 塞满每日 5 首 + 插入一条历史 failed 记录
        for i in range(5):
            await conn.execute(
                "INSERT INTO music_brought(owner, ref, title, artist, status, day) VALUES ('me', $1, 'T', 'A', 'submitted', $2)",
                f"netease:old{i}", d,
            )
        await conn.execute(
            "INSERT INTO music_brought(owner, ref, title, artist, status, day) VALUES ('me', 'youtube:retry1', 'Long Live (inst)', 'Band', 'failed', $1)",
            d,
        )
        res = await music_bring.request_ingest(
            conn, online, lib, "me", d,
            ref="youtube:retry1", title="Long Live (inst)", artist="Band", duration=900, confirmed=True,
        )
    assert res["ok"] is True and res["status"] == "submitted" and online.calls == ["youtube:retry1"]


@pytest.mark.asyncio(loop_scope="session")
async def test_attention_no_mercari_urgent_promotion(pool, clean):
    sealer = Sealer(new_key())
    today = date(2026, 11, 23)
    today_data = {
        "mail": {
            "todo": [
                {"id": "m1", "domain": "mercari.jp", "summary": "煤炉发货提醒", "action": "去便利店发货", "action_kind": "human_only"},
            ]
        }
    }
    async with pool.acquire() as conn:
        top3 = await attention.build_attention_top3(conn, sealer, today_data, today)
    assert top3 and top3[0]["kind"] == "mail" and top3[0]["badge"] == "要回"


def test_review_hub_locate_quote_anchor_non_exact_long_quote():
    turns = [
        {"idx": 0, "text": "这个项目的重构方案我们还是按模块分批上线比较稳妥。", "rendered": "我：这个项目的重构方案我们还是按模块分批上线比较稳妥。"},
    ]
    hit = review_hub.locate_quote_anchor("这个项目的重构方案我们还是按模块分批发布比较稳妥", turns, "")
    assert hit is not None and hit["valid"] is True and hit["turn_idx"] == 0 and hit["similarity"] >= 0.8


@pytest.mark.asyncio(loop_scope="session")
async def test_dev_merge_direct_enforces_full_sensitivity_and_auto_merge_rules(pool, clean):
    sealer = Sealer(new_key())
    env = card_actions.Env(sealer=sealer, nenrin=None, loop=None, today=date(2026, 11, 23))
    async with pool.acquire() as conn:
        await t3_dispatch.set_auto_merge_enabled(conn, True, "owner:test")
        # 1) Buyna / 敏感路径（含 is_sensitive=False 但目录或标题命中的）必须拦截
        d_buyna = await conn.fetchval(
            "INSERT INTO dev_deliverables(event_id, project, branch, state, title, files_changed, test_passed, is_sensitive) "
            "VALUES ('ev-buyna', 'buyna', 'feat/x', 'ready', '改首页文案', '[\"app/page.tsx\"]'::jsonb, 10, FALSE) RETURNING id"
        )
        with pytest.raises(card_actions.ActionError):
            await card_actions.check(conn, env, {"type": "dev_merge", "deliverable_id": d_buyna}, direct=True)

        # 2) 非敏感但处于 ready_unreviewed 或测试有 skipped 必须拦截
        d_unrev = await conn.fetchval(
            "INSERT INTO dev_deliverables(event_id, project, branch, state, title, files_changed, test_passed, is_sensitive) "
            "VALUES ('ev-unrev', '箱庭', 'feat/a', 'ready_unreviewed', '修小样式', '[\"web/app.js\"]'::jsonb, 5, FALSE) RETURNING id"
        )
        with pytest.raises(card_actions.ActionError):
            await card_actions.check(conn, env, {"type": "dev_merge", "deliverable_id": d_unrev}, direct=True)

        d_skip = await conn.fetchval(
            "INSERT INTO dev_deliverables(event_id, project, branch, state, title, files_changed, test_passed, test_skipped, is_sensitive) "
            "VALUES ('ev-skip', '箱庭', 'feat/b', 'ready', '修小样式', '[\"web/app.js\"]'::jsonb, 5, 1, FALSE) RETURNING id"
        )
        with pytest.raises(card_actions.ActionError):
            await card_actions.check(conn, env, {"type": "dev_merge", "deliverable_id": d_skip}, direct=True)

        # 3) 合规非敏感 ready + 零跳过 + 已过当前 head_sha 独立审查 + 开关开 -> 放行；关掉自动合并总开关 -> 拦截
        ok_sha = "a" * 40
        d_ok_item = await t3_dispatch.handle_dev_report_payload(
            conn,
            {
                "kind": "dev_deliverable",
                "event_id": "ev-ok",
                "project": "箱庭",
                "branch": "feat/c",
                "head_sha": ok_sha,
                "title": "调整按钮间距",
                "files_changed": ["hakoniwa/offers.py"],
                "diff": "+def ok_fn(): return 1\n",
                "test_passed": 12,
                "test_skipped": 0,
                "test_failed": 0,
                "coder_hand": "agy",
                "skip_auto_merge": True,
            },
            actor="cli:dev-report",
        )
        await t3_dispatch.record_deliverable_review(
            conn, d_ok_item["id"], reviewer_hand="codex", verdict="pass", head_sha=ok_sha, actor="reviewer:codex",
        )
        d_ok = d_ok_item["id"]
        await card_actions.check(conn, env, {"type": "dev_merge", "deliverable_id": d_ok}, direct=True)

        await t3_dispatch.set_auto_merge_enabled(conn, False, "owner:test")
        with pytest.raises(card_actions.ActionError):
            await card_actions.check(conn, env, {"type": "dev_merge", "deliverable_id": d_ok}, direct=True)
        await t3_dispatch.set_auto_merge_enabled(conn, True, "owner:test")


@pytest.mark.asyncio(loop_scope="session")
async def test_mcp_resolve_item_blocks_bg_spoofing_and_sensitive_accept(pool, clean):
    sealer = Sealer(new_key())
    today = date(2026, 11, 23)
    env = card_actions.Env(sealer=sealer, nenrin=None, loop=None, today=today)
    st = SimpleNamespace(
        pool=pool,
        sealer=sealer,
        brain=SimpleNamespace(env=lambda: env, today_fn=lambda: today),
    )
    async with pool.acquire() as conn:
        add_id = await confirm_cards.create(
            conn, sealer, run_id=None, key="test:add:1", mode="suggested", kind="记录", title="记个联系人",
            why="测试", action={"type": "add", "collection": "people", "data": {"name": "小林"}}, status="open",
        )
        inv_id = await confirm_cards.create(
            conn, sealer, run_id=None, key="test:inv:1", mode="suggested", kind="邀请", title="生成邀请码",
            why="测试", action={"type": "invite"}, status="open",
        )
    # 1) bg 车道禁止冒充本人采纳
    tok = nijika_bridge.set_mcp_turn_meta({"lane": "bg", "run_id": 0})
    try:
        r_bg = await nijika_mcp._mcp_resolve_item(
            st, item_id=add_id, decision="accept", quote="好的", user_text="好的，加吧", chat_ctx={"items": []},
        )
    finally:
        nijika_bridge.reset_mcp_turn_meta(tok)
    assert r_bg["ok"] is False and "后台回合" in r_bg["error"]

    # 2) 原话不匹配 user_text 拒绝
    r_miss = await nijika_mcp._mcp_resolve_item(
        st, item_id=add_id, decision="accept", quote="我同意了", user_text="今天天气真好", chat_ctx={"items": []},
    )
    assert r_miss["ok"] is False and "原话" in r_miss["error"]

    # 3) 高危卡片（invite）即使原话匹配也不允许聊天代采纳
    r_inv = await nijika_mcp._mcp_resolve_item(
        st, item_id=inv_id, decision="accept", quote="生成吧", user_text="生成吧", chat_ctx={"items": []},
    )
    assert r_inv["ok"] is False and "网页卡片" in r_inv["error"]

    # 3.5) 通过工具入口 nijika_action_op 传 run_id=0（无活跃对话，无 lane="bg" 标记）不得把 quote 当作 user_text 冒充本人
    who_nijika = Principal("key", "nijika-bridge", frozenset({"nijika", "read", "write", "sealed"}))
    r_entry_zero = await nijika_mcp.nijika_action_op(
        st, who_nijika, op="resolve_item", item_id=add_id, decision="accept", quote="好的", run_id=0,
    )
    assert r_entry_zero["ok"] is False and "原话" in r_entry_zero["error"]

    # 4) 正常活跃聊天 + 原话匹配 + 普通可逆建议 -> 放行
    r_ok = await nijika_mcp._mcp_resolve_item(
        st, item_id=add_id, decision="accept", quote="加吧", user_text="好的，加吧", chat_ctx={"items": []},
    )
    assert r_ok["ok"] is True


@pytest.mark.asyncio(loop_scope="session")
async def test_nenrin_fact_never_trusts_fabricated_source_quote(pool, clean):
    captured: list[dict] = []

    class FakeNenrin:
        async def write_fact(self, **kwargs):
            captured.append(kwargs)
            return {"fact": {"id": len(captured)}}

    sealer = Sealer(new_key())
    env = card_actions.Env(sealer=sealer, nenrin=FakeNenrin(), loop=None, today=date(2026, 11, 23))
    who = Principal("butler", "butler", frozenset({"read", "write", "sealed"}))
    act = {
        "type": "nenrin_fact", "project": "箱庭", "category": "decision", "text": "以后按新方案来",
        "source_kind": "user_decision", "source_quote": "模型自己编的一句假原话",
    }
    async with pool.acquire() as conn:
        await card_actions.execute(conn, env, act, who, ref="r1", said=True, answered_quote="")
        await card_actions.execute(conn, env, act, who, ref="r2", said=True, answered_quote="就按方案二办")
    assert captured[0]["source_kind"] == "agent_report" and "source_quote" not in captured[0]
    assert captured[1]["source_kind"] == "user_decision" and captured[1]["source_quote"] == "就按方案二办"


@pytest.mark.asyncio(loop_scope="session")
async def test_daytalk_unmatched_quotes_not_written_and_edited_diary_protected(pool, clean):
    sealer = Sealer(new_key())
    tz = ZoneInfo("Asia/Tokyo")
    d = date(2026, 11, 23)
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO butler_runs(job, trigger, model, status, input, started_at) VALUES ('ask', 'owner', 'hermes', 'done', $1, $2)",
            sealer.seal("今天在书桌前把积压的事清完了"), datetime(2026, 11, 23, 12, 0, tzinfo=tz),
        )
        # 1) 未命中的假引文不进「---原话依据---」，但正文照收
        res = await daytalk.save_talk_diary(
            conn, sealer, on_date=d, tz=tz,
            quotes=["根本没说过的一句话", "今天在书桌前把积压的事清完了"],
            body="今天一口气把积压的事收尾了。",
        )
        assert res["ok"] is True
        body_saved = sealer.open(await conn.fetchval("SELECT body FROM journal WHERE on_date=$1", d))
        assert "今天在书桌前把积压的事清完了" in body_saved
        assert "根本没说过的一句话" not in body_saved

        # 2) 模拟用户亲手改过日记（updated_at > talk_at）：没有新对话时拒绝覆盖；有新对话时仅追加「补记」保留亲笔内容
        await conn.execute(
            "UPDATE journal SET body=$1, updated_at=COALESCE(talk_at, now()) + interval '1 hour' WHERE on_date=$2",
            sealer.seal("这是我亲手改过的珍贵日记。"), d,
        )
        res_no_new = await daytalk.save_talk_diary(
            conn, sealer, on_date=d, tz=tz, quotes=[], body="试图覆盖的文字",
        )
        assert res_no_new["ok"] is False and "用户自己改过" in res_no_new["error"]

        await conn.execute(
            "INSERT INTO butler_runs(job, trigger, model, status, input, started_at) VALUES ('ask', 'owner', 'hermes', 'done', $1, $2)",
            sealer.seal("晚上又散步了半小时很舒服"), datetime(2026, 11, 23, 21, 0, tzinfo=tz),
        )
        res_app = await daytalk.save_talk_diary(
            conn, sealer, on_date=d, tz=tz, quotes=["晚上又散步了半小时很舒服"], body="晚上散步放松了一下。",
        )
        assert res_app["ok"] is True and res_app["appended"] is True
        body_after = sealer.open(await conn.fetchval("SELECT body FROM journal WHERE on_date=$1", d))
        assert "这是我亲手改过的珍贵日记。" in body_after and "补记" in body_after


@pytest.mark.asyncio(loop_scope="session")
async def test_portrait_still_blocks_dropped_and_corrected_duplicates(pool, clean):
    sealer = Sealer(new_key())
    tz = ZoneInfo("Asia/Tokyo")
    today = date(2026, 11, 23)
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO butler_runs(job, trigger, model, status, input, started_at) VALUES ('ask', 'owner', 'hermes', 'done', $1, $2)",
            sealer.seal("其实我不太喜欢熬夜赶工"), datetime(2026, 11, 23, 10, 0, tzinfo=tz),
        )
        p1 = await portrait.propose(conn, sealer, "drive", "喜欢熬夜赶工", ["其实我不太喜欢熬夜赶工"], today, tz)
        await portrait.decide(conn, sealer, p1["id"], "drop", "", today, "owner:web")
        with pytest.raises(portrait.PortraitError):
            await portrait.propose(conn, sealer, "drive", "喜欢熬夜赶工", ["其实我不太喜欢熬夜赶工"], today, tz)
