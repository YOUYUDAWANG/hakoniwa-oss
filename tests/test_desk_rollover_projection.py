"""跨夜先聊再开首页：昨晚台面的记录不能冒充今天另一件事。"""

from datetime import datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from hakoniwa import living_desk, nijika_bridge, nijika_mcp
from hakoniwa.auth import Principal
from hakoniwa.seal import Sealer


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("night_mark,lead,source", [
    ("done", True, "night-task"), ("hide", False, "night-task"), ("done", False, "night-task"),
    (None, True, "night-task"), ("hide", True, "new-task"),
])
async def test_overnight_chat_and_pack_respect_the_actual_dossier(
    pool, clean, settings, monkeypatch, night_mark, lead, source,
):
    # 跨日固定按东京 23:40 → 07:40，标记仍落在临时库的三天可见期内。
    now = datetime.now(ZoneInfo("Asia/Tokyo")).replace(hour=23, minute=40, second=0, microsecond=0) - timedelta(days=1)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz)

    monkeypatch.setattr(living_desk, "datetime", Clock)
    monkeypatch.setattr(living_desk.streams, "publish_space_event", lambda *_: None)
    sealer = Sealer(settings.seal_key.get_secret_value())
    who = Principal(kind="owner", name="test")
    brain = SimpleNamespace(now_fn=lambda: now, today_fn=lambda: now.date(), sealer=sealer)
    st = SimpleNamespace(pool=pool, brain=brain, sealer=sealer)
    cid = "dossier:new-task"
    async with pool.acquire() as conn:
        for slug, title, priority in [("main", "常规主卡", 96), ("new-task", "早晨乙", 99 if lead else 80),
                                      ("night-task", "夜间甲", 12)]:
            await living_desk.upsert_dossier(conn, sealer, slug=slug, title=title, priority=priority,
                                             due_date=(now + timedelta(days=1)).date())
        night = {"id": cid, "title": "夜间甲", "action_payload": {"kind": "open_dossier", "slug": source}}
        await living_desk.update_desk_manifest(
            conn, sealer, manifest={"lead_compass": {"title": "夜间主卡"}, "curated_cards": [night]},
            mode="evening", reason_note="", actor="nijika", today_d=now.date(),
        )
        await conn.execute("UPDATE desk_state SET created_at=$1 WHERE is_current", now)
        view = await living_desk.get_desk_snapshot(conn, sealer, today_d=now.date())
        if night_mark:
            await living_desk.mark_card(conn, sealer, card_id=cid, verdict=night_mark, today_d=now.date(),
                                        expected=(view["version"], view["updated_at"]))
            await conn.execute("UPDATE desk_card_marks SET created_at=$1", now)
        now += timedelta(hours=8)
        first_chat = await nijika_bridge._build_pulse_header(conn, brain)
        pack = await nijika_mcp.nijika_desk_op(st, who, op="pack")
        home = await living_desk.get_desk_snapshot(conn, sealer, today_d=now.date())
        assert home["overnight_replaced"] and home["updated_at"] is None
        if source == "new-task":
            # 标题换成了早晨乙，但就是昨晚收起的同一件事；不宣告办结，也不在聊天里重新催。
            assert "早晨乙" not in first_chat and not pack["desk_now"]["lead"]
            assert "早晨乙" in home["marked_titles"]
            assert [(r["title"], r["he"]) for r in pack["he_marked"]] == [("夜间甲", "收起了")]
            assert any(r.get("dossier_slug") == "new-task" for r in pack["deadlines"])
            return

        expected_lead = "早晨乙" if lead else "常规主卡"
        assert f"主位卡「{expected_lead}」" in first_chat and "夜间主卡" not in first_chat
        assert (home["manifest"]["lead_compass"] or {}).get("title") == pack["desk_now"]["lead"] == expected_lead
        cards = [c["title"] for c in home["manifest"]["curated_cards"]]
        assert cards == pack["desk_now"]["cards"] and ("早晨乙" in cards) == (not lead)
        assert "早晨乙" not in home["marked_titles"]
        deadlines = {row["dossier_slug"] for row in pack["deadlines"] if row["source"] == "卷宗"}
        assert "new-task" in deadlines and ("night-task" in deadlines) == (night_mark != "done")
        expected_marks = [("夜间甲", "做完了" if night_mark == "done" else "收起了")] if night_mark else []
        assert [(row["title"], row["he"]) for row in pack["he_marked"]] == expected_marks

        await living_desk.mark_card(conn, sealer, card_id=cid, verdict="done", today_d=now.date(),
                                    expected=(home["version"], home["updated_at"]))
        after = await nijika_mcp.nijika_desk_op(st, who, op="pack")
        assert [(r["title"], r["he"]) for r in after["he_marked"]] == [("早晨乙", "做完了"), *expected_marks]
        assert {r["dossier_slug"] for r in after["deadlines"] if r["source"] == "卷宗"} == deadlines - {"new-task"}
        assert "主位卡「早晨乙」" not in await nijika_bridge._build_pulse_header(conn, brain)
