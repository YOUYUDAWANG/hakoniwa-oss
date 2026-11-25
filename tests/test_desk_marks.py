"""台面上的卡可以「做完了」或「收起」；编程交付卡要说清是哪件活（2026-11-12）。

用户看着台面说：上面那张卡「看起来像是通知 但是完全没法消掉 就不太合理」；下面那张 Codex 的交付卡
「他的这个报告写了和没写一样 我都完全不知道他做了什么」。"""

from __future__ import annotations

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

        # 她自己放上去的：显示，而且用的是现在的状态和说明；他可以收起
        snap = await living_desk.update_desk_manifest(
            conn, sealer,
            manifest={"lead_compass": {"title": "看一眼对话的修复"}, "curated_cards": [],
                      "workshop_strip": {"items": [{"deliverable_id": deliv_id, "note": "这份和下午已经上线的修复是同一件事，建议不要了。"}]}},
            reason_note="这件改动值得你看", actor="nijika", today_d=TODAY)
        assert [w["task_title"] for w in snap["manifest"]["workshop_strip"]["items"]] == ["修复新空间底部对话丢真回复"]
        # 她摆这张卡时写的那句话跟着卡走（卡片上显示这句，不显示编程手那句套话）
        assert snap["manifest"]["workshop_strip"]["items"][0]["nijika_note"] == "这份和下午已经上线的修复是同一件事，建议不要了。"
        hidden = await living_desk.mark_card(conn, sealer, card_id=f"ws:{deliv_id}", verdict="hide", today_d=TODAY)
        assert hidden["manifest"]["workshop_strip"]["items"] == []

    pack = await desk_pack.build(pool, sealer, now_dt=NOW, today_d=TODAY)
    assert pack["handoffs"][0]["task"] == "修复新空间底部对话丢真回复" and pack["handoffs"][0]["files_changed"] == 3
    assert "别照抄 report" in pack["note"]
