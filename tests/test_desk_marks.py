"""台面上的卡可以「做完了」或「收起」；编程交付卡要说清是哪件活（2026-11-12）。

用户看着台面说：上面那张卡「看起来像是通知 但是完全没法消掉 就不太合理」；下面那张 Codex 的交付卡
「他的这个报告写了和没写一样 我都完全不知道他做了什么」。"""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime

import pytest

from hakoniwa import desk_pack, living_desk
from hakoniwa.seal import Sealer

TODAY = date(2026, 11, 12)
NOW = datetime(2026, 11, 12, 10, 0, tzinfo=UTC)


async def _her_desk(conn, sealer, **extra):
    await living_desk.upsert_dossier(conn, sealer, slug="ship-stand", title="千咲立牌这一单", narrative="标了当日发货。", half_step="", due_date=None)
    return await living_desk.update_desk_manifest(
        conn, sealer,
        manifest={"lead_compass": {"title": "把立牌寄掉", "why_now": "标了当日发货。", "dossier_slug": "ship-stand",
                                   "action_payload": {"kind": "open_dossier", "slug": "ship-stand"}},
                  "curated_cards": [{"id": "call", "title": "认证来电", "summary": "明天白天再接。"}], **extra},
        reason_note="今晚只这一件", actor="nijika", today_d=TODAY,
    )


@pytest.mark.asyncio(loop_scope="session")
async def test_he_can_mark_cards_done_or_hide_them_and_she_sees_it_next_time(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        await conn.execute("DELETE FROM desk_card_marks")
        desk = await _her_desk(conn, sealer)
        assert desk["cleared"] is False and desk["reason_hidden"] is False

        # 收起副卡：这一版里不再出现，她摆的那一版本身不动
        after_hide = await living_desk.mark_card(conn, sealer, card_id="call", verdict="hide", today_d=TODAY)
        assert after_hide["manifest"]["curated_cards"] == [] and after_hide["manifest"]["lead_compass"]["title"] == "把立牌寄掉"
        assert after_hide["cleared"] is False

        # 主位做完了：卡没了，连着的卷宗一并结案，这一版算全处理完
        after_done = await living_desk.mark_card(conn, sealer, card_id="lead-compass", verdict="done", today_d=TODAY)
        assert after_done["manifest"]["lead_compass"] is None and after_done["cleared"] is True
        assert await conn.fetchval("SELECT status FROM dossiers WHERE slug='ship-stand'") == "resolved"

        # 同一版同一张卡，重复做完和另一端迟到的「先不看」都不能撤销完成或刷新处理时间。
        settled = await living_desk.recent_marks(conn, sealer)
        for verdict in ("done", "hide"):
            reply = await living_desk.mark_card(conn, sealer, card_id="lead-compass", verdict=verdict,
                                                today_d=TODAY, expected=(desk["version"], desk["updated_at"]))
            assert reply["cleared"] is True
            assert await living_desk.recent_marks(conn, sealer) == settled

        # 最上面那句话也能收起
        assert (await living_desk.mark_card(conn, sealer, card_id="reason", verdict="hide", today_d=TODAY))["reason_hidden"] is True

        # 不认识的卡、不认识的动作：拒绝，不乱记
        with pytest.raises(ValueError):
            await living_desk.mark_card(conn, sealer, card_id="没有这张", verdict="done", today_d=TODAY)
        with pytest.raises(ValueError):
            await living_desk.mark_card(conn, sealer, card_id="call", verdict="删除", today_d=TODAY)

        # 存下来的标题是封存的
        assert all(r["title_sealed"].startswith("enc:v1:") for r in await conn.fetch("SELECT title_sealed FROM desk_card_marks"))

    # 她下次摆台面时在材料包里看得到他点过什么
    pack = await desk_pack.build(pool, sealer, now_dt=NOW, today_d=TODAY)
    marked = {(m["title"], m["he"]) for m in pack["he_marked"]}
    assert ("把立牌寄掉", "做完了") in marked and ("认证来电", "收起了") in marked

    # 她重新摆一版：旧版上的标记不会带到新版上
    async with pool.acquire() as conn:
        again = await _her_desk(conn, sealer)
        assert again["manifest"]["lead_compass"]["title"] == "把立牌寄掉" and again["cleared"] is False and again["reason_hidden"] is False
        # 退回上一版再摆，新的一版会重用同一个版本号：旧标记不能把新摆的卡藏掉
        ver = again["version"]
        await living_desk.mark_card(conn, sealer, card_id="lead-compass", verdict="hide", today_d=TODAY)
        await living_desk.rollback_desk(conn, sealer, today_d=TODAY)
        reused = await _her_desk(conn, sealer)
        assert reused["version"] == ver and reused["manifest"]["lead_compass"]["title"] == "把立牌寄掉"


@pytest.mark.asyncio(loop_scope="session")
async def test_handoff_card_says_which_job_and_what_is_asked_and_only_shows_if_she_put_it(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        await conn.execute("DELETE FROM desk_card_marks")
        item_id = await conn.fetchval(
            """INSERT INTO butler_items(run_id, key, kind, mode, title, status) VALUES (NULL, 't-handoff-item', '派活', 'done', $1, 'accepted') RETURNING id""",
            sealer.seal("修复新空间底部对话丢真回复"))
        deliv_id = await conn.fetchval(
            """INSERT INTO dev_deliverables(event_id, item_id, project, title, summary, state, files_changed, test_passed, coder_hand)
               VALUES ('t-handoff-2', $1, '箱庭', '箱庭：处理那条记录 审查出的 #/space 明', '已在独立副本完成改动并通过全部 117 项测试核对。',
                       'ready_unreviewed', '["a.py", "b.js", "c.css"]'::jsonb, 117, 'codex') RETURNING id""", item_id)

        # 还没人摆台面：照实列出来，并且说得清是哪件活、动了几个文件、要他做什么
        strip = (await living_desk.get_desk_snapshot(conn, sealer, today_d=TODAY))["manifest"]["workshop_strip"]["items"]
        assert strip[0]["task_title"] == "修复新空间底部对话丢真回复" and strip[0]["files_count"] == 3
        assert strip[0]["state_words"] == "改好了，还没有人复查，等你点头才上线" and strip[0]["awaiting"] is True
        assert strip[0]["state_fact"] == "还没有人复查过，也还没上线"
        assert strip[0]["checks_words"] == "117 项检查通过" and strip[0]["review_words"] == "没有人复查过"   # 检查、复查的说法也是
        # 有没有复查过以状态为准（线上有状态写着没复查、复查结论一栏却非空的记录）
        await conn.execute("UPDATE dev_deliverables SET review_verdict = 'pending' WHERE id = $1", deliv_id)
        assert (await living_desk._build_live_workshop_strip(conn, sealer))["items"][0]["reviewed"] is False

        # 旧代码在她摆的那一刻顺手存进清单的交付卡（没有「她放的」标记）：不显示
        legacy = {"lead_compass": {"id": "lead-compass", "title": "把立牌寄掉"}, "curated_cards": [],
                  "workshop_strip": {"active_count": 1, "items": [{"deliverable_id": deliv_id, "title": "旧存的"}]}}
        import json
        await conn.execute("UPDATE desk_state SET is_current = false")
        await conn.execute(
            """INSERT INTO desk_state(version, mode, cartridge_slug, manifest_sealed, reason_note, actor, is_current)
               VALUES ((SELECT COALESCE(MAX(version), 0) + 1 FROM desk_state), 'morning', 'sunlit', $1, '今晚只这一件', 'nijika', true)""",
            sealer.seal(json.dumps(legacy, ensure_ascii=False)))
        assert (await living_desk.get_desk_snapshot(conn, sealer, today_d=TODAY))["manifest"]["workshop_strip"]["items"] == []

        # 同号手摆卡与未展示的实时交付各自独立，后者的版本凭据不能让前者收起后又出现。
        cid = f"ws:{deliv_id}"
        await conn.execute("UPDATE dev_deliverables SET head_sha=$1 WHERE id=$2", "a" * 40, deliv_id)
        own = await living_desk.update_desk_manifest(
            conn, sealer, manifest={"lead_compass": {"id": cid, "title": "手摆自己的编号"}}, today_d=TODAY)
        assert not own["manifest"]["workshop_strip"]["items"]
        own_hidden = await living_desk.mark_card(conn, sealer, card_id=cid, verdict="hide", today_d=TODAY,
                                               expected=(own["version"], own["updated_at"]))
        assert not own_hidden["manifest"]["lead_compass"]

        # 同页同时展示两个相同编号时，不能把旧端的不带凭据动作擅自给其中任一个。
        both = await living_desk.update_desk_manifest(
            conn, sealer, manifest={"lead_compass": {"id": cid, "title": "手摆自己的编号"},
                                    "workshop_strip": {"items": [{"deliverable_id": deliv_id}]}}, today_d=TODAY)
        assert both["manifest"]["lead_compass"]["id"] == cid and both["manifest"]["workshop_strip"]["items"]
        history = await living_desk.recent_marks(conn, sealer)
        with pytest.raises(ValueError, match="编号相同"):
            await living_desk.mark_card(conn, sealer, card_id=cid, verdict="hide", today_d=TODAY,
                                        expected=(both["version"], both["updated_at"]))
        assert await living_desk.recent_marks(conn, sealer) == history

        # 她自己放上去的：显示，而且用的是现在的状态和说明；他可以收起
        snap = await living_desk.update_desk_manifest(
            conn, sealer,
            manifest={"lead_compass": {"title": "看一眼对话的修复"}, "curated_cards": [],
                      "workshop_strip": {"items": [{"deliverable_id": deliv_id, "note": "这份和下午已经上线的修复是同一件事，建议不要了。"}]}},
            reason_note="这件改动值得你看", actor="nijika", today_d=TODAY)
        assert [w["task_title"] for w in snap["manifest"]["workshop_strip"]["items"]] == ["修复新空间底部对话丢真回复"]
        # 她摆这张卡时写的那句话跟着卡走（卡片上显示这句，不显示编程手那句套话）
        assert snap["manifest"]["workshop_strip"]["items"][0]["nijika_note"] == "这份和下午已经上线的修复是同一件事，建议不要了。"
        token = snap["manifest"]["workshop_strip"]["items"][0]["mark_token"]
        hidden = await living_desk.mark_card(conn, sealer, card_id=cid, verdict="hide", today_d=TODAY,
                                            expected=(snap["version"], snap["updated_at"]), expected_mark_token=token)
        assert hidden["manifest"]["workshop_strip"]["items"] == []
        await conn.execute("UPDATE dev_deliverables SET head_sha=$1 WHERE id=$2", "b" * 40, deliv_id)
        fresh = (await living_desk.get_desk_snapshot(conn, sealer, today_d=TODAY))["manifest"]["workshop_strip"]["items"]
        assert len(fresh) == 1 and fresh[0]["mark_token"] != token

    pack = await desk_pack.build(pool, sealer, now_dt=NOW, today_d=TODAY)
    assert pack["handoffs"][0]["task"] == "修复新空间底部对话丢真回复" and pack["handoffs"][0]["files_changed"] == 3
    assert "别照抄 report" in pack["note"]


@pytest.mark.asyncio(loop_scope="session")
async def test_placeholder_lead_cannot_be_marked_and_live_t3_thread_can_be_hidden(pool, clean, settings):
    """线上复现回归（desk_hide:64 / desk_hide:85-87）：
    1) 占位主卡「现在没有等你定的事」（id=empty）不允许被写入 desk_card_marks，历史脏记录也不污染 marked_titles / recent_marks / feedback；
    2) 正在运行的手动会话、后台自动派单/自进化（is_dispatch=TRUE）及报错会话不得挤占首页台面；
    3) 只有真正 waiting 等答复的手动 T3 会话会上台面，带中文短标「等你答复」，且点「收起」可真正隐藏。"""
    from hakoniwa import feedback
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        await conn.execute("DELETE FROM desk_card_marks")
        await conn.execute("DELETE FROM desk_state")
        await conn.execute(
            """INSERT INTO t3_threads(environment_id, thread_id, project, title_sealed, status, is_dispatch, archived, settled, environment_label)
               VALUES
                 ('71660d1b-env', 'thread-running-1', '箱庭', $1, 'running', FALSE, FALSE, FALSE, 'MacBook'),
                 ('71660d1b-env', 'thread-failed-1', '箱庭', $2, 'failed', FALSE, FALSE, FALSE, 'MacBook'),
                 ('27c092e2-env', 'mcp:auto-evolve-1', '箱庭', $3, 'waiting', TRUE, FALSE, FALSE, 'nijika WSL'),
                 ('71660d1b-env', 'thread-live-1', '箱庭', $4, 'waiting', FALSE, FALSE, FALSE, 'MacBook')""",
            sealer.seal("影音播放器功能查漏补缺"),
            sealer.seal("历史报错旧单"),
            sealer.seal("自进化 · 箱庭 · hakoniwa-friction"),
            sealer.seal("MacBook 实机诊断"),
        )
        snap = await living_desk.get_desk_snapshot(conn, sealer, today_d=TODAY)
        assert snap["manifest"]["lead_compass"]["id"] == "empty"
        ws_items = snap["manifest"]["workshop_strip"]["items"]
        assert len(ws_items) == 1
        assert ws_items[0]["id"] == "t3:71660d1b:thread-live-1"
        assert ws_items[0]["state_short"] == "等你答复" and ws_items[0]["state_words"] == "等你答复"

        # 占位主卡不得被标记或写入 desk_card_marks
        with pytest.raises(ValueError):
            await living_desk.mark_card(conn, sealer, card_id="empty", verdict="hide", today_d=TODAY)
        assert await conn.fetchval("SELECT count(*) FROM desk_card_marks") == 0

        # 即便库里残留旧版写入的 empty 脏记录，也不应污染 marked_titles / recent_marks / feedback
        await conn.execute(
            "INSERT INTO desk_card_marks(desk_version, desk_stamp, card_id, title_sealed, verdict) VALUES (0, $1, 'empty', $2, 'hide')",
            living_desk._EPOCH, sealer.seal("现在没有等你定的事"),
        )
        snap_dirty = await living_desk.get_desk_snapshot(conn, sealer, today_d=TODAY)
        assert "现在没有等你定的事" not in snap_dirty["marked_titles"]
        assert await living_desk.recent_marks(conn, sealer) == []
        assert await feedback.desk_marks(conn, sealer) == []

        # 实时 T3 会话卡可以正常收起并从台面消失
        hidden = await living_desk.mark_card(conn, sealer, card_id="t3:71660d1b:thread-live-1", verdict="hide", today_d=TODAY)
        assert hidden["manifest"]["workshop_strip"]["items"] == []
        assert hidden["cleared"] is True
        marks_out = await living_desk.recent_marks(conn, sealer)
        assert len(marks_out) == 1 and marks_out[0]["title"] == "MacBook 实机诊断" and marks_out[0]["he"] == "收起了"


@pytest.mark.asyncio(loop_scope="session")
async def test_mark_card_is_idempotent_across_retries_settled_items_and_version_advance(pool, clean, settings):
    """收口期回归（年轮 ref ②：台面卡片处理频发 409）：
    1) 同版重复提交（连点/多端/10s 自动收卡竞态）幂等返回最新快照；先收起再改判「做完了」会更新 verdict 并结案关联卷宗；
    2) 动态合成台面的 item:<id> 在就地拍板后已非 pending，随后自动发 mark_card(done) 幂等不报 409；不存在的 item:999999 仍拒；
    3) 台面刚被虹夏换了新版，旧标签页点上一版的卡不报 409，若点「做完了」顺手结案其卷宗且不污染新版标记。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        await conn.execute("DELETE FROM desk_card_marks")
        await conn.execute("DELETE FROM desk_state")

        # 1) 同版重复点 + hide→done 改判结案卷宗
        await _her_desk(conn, sealer)
        first = await living_desk.mark_card(conn, sealer, card_id="lead-compass", verdict="hide", today_d=TODAY)
        assert first["manifest"]["lead_compass"] is None
        assert await conn.fetchval("SELECT status FROM dossiers WHERE slug='ship-stand'") == "active"
        # 重复 hide：幂等返回最新快照，不抛 ValueError(409)
        repeat = await living_desk.mark_card(conn, sealer, card_id="lead-compass", verdict="hide", today_d=TODAY)
        assert repeat["manifest"]["lead_compass"] is None and repeat["version"] == first["version"]
        # 改判 done：更新 verdict 并把关联卷宗一并结案
        upgraded = await living_desk.mark_card(conn, sealer, card_id="lead-compass", verdict="done", today_d=TODAY)
        assert upgraded["manifest"]["lead_compass"] is None
        assert await conn.fetchval("SELECT verdict FROM desk_card_marks WHERE card_id='lead-compass'") == "done"
        assert await conn.fetchval("SELECT status FROM dossiers WHERE slug='ship-stand'") == "resolved"

        # 2) 台面换新版后，旧标签页点了上一版的副卡：不抛 409、结案旧卡卷宗、返回新版且不污染新版标记
        await living_desk.upsert_dossier(conn, sealer, slug="old-dossier", title="旧版卷宗", narrative="说明", half_step="", due_date=None)
        older = await living_desk.update_desk_manifest(
            conn, sealer,
            manifest={
                "lead_compass": {"id": "lead-old", "title": "旧版主卡", "dossier_slug": "old-dossier"},
                "curated_cards": [{"id": "old-card", "title": "旧版副卡", "action_payload": {"kind": "open_dossier", "slug": "old-dossier"}}],
            },
            reason_note="旧版", actor="nijika", today_d=TODAY,
        )
        newer = await living_desk.update_desk_manifest(
            conn, sealer,
            manifest={"lead_compass": {"id": "lead-new", "title": "新版主卡"}, "curated_cards": []},
            reason_note="新版", actor="nijika", today_d=TODAY,
        )
        hidden = await living_desk.mark_card(conn, sealer, card_id="old-card", verdict="hide", today_d=TODAY)
        assert hidden["version"] == newer["version"]
        assert await conn.fetchval("SELECT verdict FROM desk_card_marks WHERE desk_version = $1 AND card_id = 'old-card'", older["version"]) == "hide"
        assert await conn.fetchval("SELECT status FROM dossiers WHERE slug='old-dossier'") == "active"
        stale_res = await living_desk.mark_card(conn, sealer, card_id="old-card", verdict="done", today_d=TODAY)
        assert stale_res["version"] == newer["version"]
        assert stale_res["manifest"]["lead_compass"]["id"] == "lead-new"
        assert await conn.fetchval("SELECT status FROM dossiers WHERE slug='old-dossier'") == "resolved"
        assert await conn.fetchval("SELECT count(*) FROM desk_card_marks WHERE desk_version = $1", newer["version"]) == 0

        # 3) 动态合成台面下 item:<id> 就地拍板结案后，10s 延迟收卡幂等不抛 409；瞎传不存在的 item 仍抛 ValueError
        await conn.execute("DELETE FROM desk_state")
        await conn.execute("UPDATE dossiers SET status = 'archived'")
        iid = await conn.fetchval(
            "INSERT INTO butler_items(run_id, key, kind, mode, title, status) VALUES (NULL, 't-settled-409', '叩问', 'suggested', $1, 'accepted') RETURNING id",
            sealer.seal("刚定完的叩问"),
        )
        settled_snap = await living_desk.mark_card(conn, sealer, card_id=f"item:{iid}", verdict="done", today_d=TODAY)
        assert settled_snap["ok"] is True
        assert await conn.fetchval("SELECT count(*) FROM desk_card_marks WHERE card_id = $1", f"item:{iid}") == 0
        with pytest.raises(ValueError):
            await living_desk.mark_card(conn, sealer, card_id="item:9999999", verdict="done", today_d=TODAY)


@pytest.mark.asyncio(loop_scope="session")
async def test_hide_records_still_open_card_displaced_from_dynamic_desk(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        item_id = await conn.fetchval(
            "INSERT INTO butler_items (key, kind, mode, title, status) VALUES ('old', '叩问', 'suggested', $1, 'open') RETURNING id",
            sealer.seal("稍后再看的事项"),
        )
        card_id = f"item:{item_id}"
        original = await living_desk.get_desk_snapshot(conn, sealer, today_d=TODAY)
        assert original["manifest"]["lead_compass"]["id"] == card_id

        await conn.executemany(
            "INSERT INTO butler_items (key, kind, mode, title, status) VALUES ($1, '叩问', 'suggested', $2, 'open')",
            [(f"new-{i}", sealer.seal(f"较新的事项 {i}")) for i in range(4)],
        )
        before = await living_desk.get_desk_snapshot(conn, sealer, today_d=TODAY)
        assert all(card["id"] != card_id for card in [before["manifest"]["lead_compass"], *before["manifest"]["curated_cards"]])

        for _ in range(2):
            snap = await living_desk.mark_card(conn, sealer, card_id=card_id, verdict="hide", today_d=TODAY)
            assert snap["ok"] is True
        marks = await living_desk.recent_marks(conn, sealer)
        assert [(m["card_id"], m["title"], m["he"]) for m in marks] == [(card_id, "稍后再看的事项", "收起了")]
        assert await conn.fetchval("SELECT status FROM butler_items WHERE id = $1", item_id) == "open"
        await conn.execute("UPDATE butler_items SET status = 'accepted' WHERE id <> $1", item_id)
        after = await living_desk.get_desk_snapshot(conn, sealer, today_d=TODAY)
        assert after["manifest"]["lead_compass"] is None


@pytest.mark.asyncio(loop_scope="session")
async def test_desk_strip_excludes_self_evolve_and_background_failed_deliverables(pool, clean, settings):
    """线上复现回归（desk_hide:97 / 交付单 #195）：
    1) 非敏感自进化交付单（含 conflict_blocked / ready / merging 等）不得挤占首页台面工坊条或材料包 handoffs，也不得挤占正常交付名额；
    2) 普通交付单的 conflict_blocked / failed / needs_fix 已转后台重做或虹夏排查，不占首页台面；
    3) 真正等本人拍板的敏感自进化交付单（is_sensitive=true 且 ready）与正常待定/重改交付单仍照常展示。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        await conn.execute("DELETE FROM desk_card_marks")
        await conn.execute("DELETE FROM desk_state")
        await conn.execute(
            """INSERT INTO dev_deliverables(event_id, origin, project, title, state, is_sensitive)
               VALUES
                 ('evolve-195-conf', 'self-evolve', '箱庭', '[自进化] 收敛样式净减701行', 'conflict_blocked', FALSE),
                 ('evolve-196-ready', 'self-evolve', '箱庭', '[自进化] 后台巡检小修', 'ready', FALSE),
                 ('evolve-197-sens', 'self-evolve', '箱庭', '[自进化] 涉及鉴权的敏感建议', 'ready', TRUE),
                 ('t-norm-conf', 't3-wsl', '箱庭', '自动对齐中的冲突单', 'conflict_blocked', FALSE),
                 ('t-norm-fail', 't3-wsl', '箱庭', '门禁没过的排查单', 'failed', FALSE),
                 ('t-norm-ready', 't3-wsl', '箱庭', '等你点头的正常改动', 'ready', FALSE)"""
        )
        snap = await living_desk.get_desk_snapshot(conn, sealer, today_d=TODAY)
        ws_titles = [w["title"] for w in snap["manifest"]["workshop_strip"]["items"]]
        assert set(ws_titles) == {"[自进化] 涉及鉴权的敏感建议", "等你点头的正常改动"}
        assert "[自进化] 收敛样式净减701行" not in ws_titles
        assert "[自进化] 后台巡检小修" not in ws_titles
        assert "自动对齐中的冲突单" not in ws_titles
        assert "门禁没过的排查单" not in ws_titles

    pack = await desk_pack.build(pool, sealer, now_dt=NOW, today_d=TODAY)
    handoff_tasks = {h["task"] for h in pack["handoffs"]}
    assert handoff_tasks == {"[自进化] 涉及鉴权的敏感建议", "等你点头的正常改动"}


@pytest.mark.asyncio(loop_scope="session")
async def test_same_card_concurrent_marks_both_return_fresh_view(pool, clean, settings, monkeypatch):
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        desk = await _her_desk(conn, sealer)

    # 两端均已看到同一张主卡，再放行写入；不能用第一个写入前的快照答复第二端。
    ready = asyncio.Barrier(2)
    write = living_desk._mark_current_card

    async def together(*args, **kwargs):
        await ready.wait()
        return await write(*args, **kwargs)

    events = []
    monkeypatch.setattr(living_desk, "_mark_current_card", together)
    monkeypatch.setattr(living_desk.streams, "publish_space_event", lambda event, payload: events.append(event))

    async def mark():
        async with pool.acquire() as conn:
            return await living_desk.mark_card(conn, sealer, card_id="lead-compass", verdict="done",
                                               today_d=TODAY, expected=(desk["version"], desk["updated_at"]))

    replies = await asyncio.wait_for(asyncio.gather(mark(), mark()), timeout=10)
    assert all(reply["manifest"]["lead_compass"] is None for reply in replies)
    assert events == ["desk_patch"]
    assert await pool.fetchval("SELECT count(*) FROM desk_card_marks WHERE card_id='lead-compass'") == 1


@pytest.mark.asyncio(loop_scope="session")
async def test_desk_done_waiting_while_another_device_hides_keeps_transition_order(pool, clean, settings, monkeypatch):
    """做完请求先到、后落库，不能把处理和结案时间倒拨到收起之前。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn, pool.acquire() as other:
        desk = await _her_desk(conn, sealer)
        mark = dict(card_id="lead-compass", today_d=TODAY, expected=(desk["version"], desk["updated_at"]))
        write = living_desk._mark_current_card

        hidden_at = None

        async def interleave(client, *args, **kwargs):
            nonlocal hidden_at
            if client is conn:
                await living_desk.mark_card(other, sealer, verdict="hide", **mark)
                hidden_at = await other.fetchval("SELECT created_at FROM desk_card_marks WHERE card_id='lead-compass'")
            return await write(client, *args, **kwargs)

        monkeypatch.setattr(living_desk, "_mark_current_card", interleave)
        await living_desk.mark_card(conn, sealer, verdict="done", **mark)
        row = await conn.fetchrow("SELECT verdict, created_at FROM desk_card_marks WHERE card_id='lead-compass'")
        closed = await conn.fetchval("SELECT updated_at FROM dossiers WHERE slug='ship-stand' AND status='resolved'")
        assert row["verdict"] == "done"
        assert hidden_at is not None and hidden_at <= row["created_at"] == closed


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("kind", ["wish", "open_dossier"])
async def test_lead_shortcut_only_links_a_dossier_for_a_dossier_action(pool, clean, settings, kind):
    """同名的心愿和卷宗是两件事，主卡只指向心愿时不能顺带结案卷宗。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        await living_desk.upsert_dossier(conn, sealer, slug="book", title="还书")
        await living_desk.upsert_wish(conn, sealer, slug="book", title="新书到货")
        desk = await living_desk.update_desk_manifest(
            conn, sealer, today_d=TODAY,
            manifest={"lead_compass": {"title": "处理书单", "action_payload": {"kind": kind, "slug": "book"}}},
        )
        await living_desk.mark_card(conn, sealer, card_id="lead-compass", verdict="done", today_d=TODAY,
                                    expected=(desk["version"], desk["updated_at"]))
        expected = "resolved" if kind == "open_dossier" else "active"
        assert (await living_desk.get_dossier(conn, sealer, "book"))["status"] == expected
