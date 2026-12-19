"""年轮 ref：台面换日时，手摆卡的 ID 不是所指卷宗的凭据。"""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from starlette.testclient import TestClient

from hakoniwa import living_desk, server
from hakoniwa.seal import Sealer


def _clock(monkeypatch, now):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now().astimezone(tz)

    monkeypatch.setattr(living_desk, "datetime", Clock)
    monkeypatch.setattr(server, "today", lambda: now().date())
    monkeypatch.setattr(living_desk.streams, "publish_space_event", lambda *_: None)


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("hour", [0, 5])
@pytest.mark.parametrize("target,old_title,verdict", [
    ("night-task", "夜间甲", "done"),
    ("night-task", "夜间甲", "hide"),
    ("night-task", "早晨乙", "done"),  # 连标题都相同，仍是另一件事。
    ("new-task", "夜间甲", "hide"),    # 同一卷宗改了文案，收起仍有效。
    (None, "早晨乙", "hide"),          # 缺少卷宗关联，不因同名同 ID 就推断同源。
])
async def test_rollover_same_card_id_uses_real_dossier(pool, clean, settings, monkeypatch, hour, target, old_title, verdict):
    boundary = datetime(2026, 12, 13, hour, tzinfo=ZoneInfo("Asia/Tokyo"))
    at = boundary - timedelta(minutes=20)
    _clock(monkeypatch, lambda: at)
    sealer = Sealer(settings.seal_key.get_secret_value())
    cid = "dossier:new-task"
    action = {"kind": "open_dossier", "slug": target} if target else {}
    async with pool.acquire() as conn:
        for slug, title, priority in [("first", "主卡", 95), ("new-task", "早晨乙", 80), ("night-task", "夜间甲", 40)]:
            await living_desk.upsert_dossier(conn, sealer, slug=slug, title=title, priority=priority)
        await living_desk.update_desk_manifest(
            conn, sealer,
            manifest={
                "lead_compass": {"title": "夜里"},
                "curated_cards": [{"id": cid, "title": old_title, "action_payload": action}],
            },
            mode="evening", actor="nijika", today_d=at.date(), now_dt=at,
        )
        await conn.execute("UPDATE desk_state SET created_at=$1 WHERE is_current", at)

    path = "/api/space/desk"
    app = server.build_app(settings.model_copy(update={"dev_owner": True, "background_loops": False}))
    with TestClient(app, client=("127.0.0.1", 5000), headers={"Origin": settings.origin}) as client:
        def mark(view, action):
            response = client.post(path + "/mark", json={
                "card_id": cid, "verdict": action,
                "expected_version": view["version"], "expected_updated_at": view["updated_at"],
            })
            assert response.status_code == 200, response.text

        night = client.get(path).json()
        assert not night["overnight_replaced"]
        mark(night, verdict)
        at = boundary - timedelta(seconds=1)
        before = client.get(path).json()
        assert not before["overnight_replaced"] and old_title in before["marked_titles"]
        original = await living_desk.recent_marks(pool, sealer)
        assert [(m["title"], m["he"]) for m in original] == [(old_title, "做完了" if verdict == "done" else "收起了")]

        at = boundary
        morning = client.get(path).json()
        assert morning["overnight_replaced"] and morning["version"] == night["version"]
        assert await living_desk.recent_marks(pool, sealer) == original
        assert (await living_desk.get_dossier(pool, sealer, "new-task"))["status"] == "active"
        visible = [c["id"] for c in morning["manifest"]["curated_cards"]]
        if target == "new-task":
            assert cid not in visible and "早晨乙" in morning["marked_titles"]
        else:
            assert cid in visible and "早晨乙" not in morning["marked_titles"]
            mark(morning, "done")
            assert (await living_desk.get_dossier(pool, sealer, "new-task"))["status"] == "resolved"
            marks = await living_desk.recent_marks(pool, sealer)
            assert marks[1:] == original
            assert (marks[0]["card_id"], marks[0]["title"], marks[0]["he"]) == (cid, "早晨乙", "做完了")


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("same", [False, True])
async def test_item_id_is_not_the_hand_placed_target(pool, clean, settings, monkeypatch, same):
    sealer = Sealer(settings.seal_key.get_secret_value())
    night = datetime(2026, 12, 12, 23, 40, tzinfo=ZoneInfo("Asia/Tokyo"))
    day = night + timedelta(hours=8)
    _clock(monkeypatch, lambda: night)
    async with pool.acquire() as conn:
        ids = [await conn.fetchval(
            """INSERT INTO butler_items(key, kind, mode, title, status)
               VALUES ($1, '叩问', 'suggested', $2, 'open') RETURNING id""",
            name, sealer.seal(name),
        ) for name in ("决定甲", "决定乙")]
        cid = f"item:{ids[1]}"
        action = {"kind": "butler_item", "item_id": ids[1] if same else ids[0]}
        card = {"id": cid, "title": "夜里决定", "action_payload": action}
        await living_desk.update_desk_manifest(
            conn, sealer, mode="evening", today_d=night.date(),
            manifest={"lead_compass": {"title": "夜里"}, "curated_cards": [card]},
        )
        await conn.execute("UPDATE desk_state SET created_at=$1 WHERE is_current", night)
        snap = await living_desk.get_desk_snapshot(conn, sealer, today_d=night.date())
        await living_desk.mark_card(conn, sealer, card_id=cid, verdict="hide", today_d=night.date(),
                                    expected=(snap["version"], snap["updated_at"]))
        morning = await living_desk.get_desk_snapshot(conn, sealer, today_d=day.date(), now_dt=day)
        m = morning["manifest"]
        visible = [c["id"] for c in [m["lead_compass"], *m["curated_cards"]] if c]
        assert (cid in visible) == (not same)
        assert ("决定乙" in morning["marked_titles"]) == same
        assert await conn.fetchval("SELECT count(*) FROM butler_items WHERE status='open'") == 2
