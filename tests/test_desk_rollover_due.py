"""只收起明确关联的本期提醒；不能从重名卡或事后更换的卷宗证据倒推。"""

from datetime import datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from hakoniwa import living_desk, nijika_bridge
from hakoniwa.seal import Sealer


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("night_done", [False, True])
@pytest.mark.parametrize("day_mark", ["hide", "done"])
async def test_overnight_dossier_due_keeps_the_exact_occurrence(pool, clean, settings, monkeypatch, night_done, day_mark):
    now = datetime(2026, 12, 12, 23, 40, tzinfo=ZoneInfo("Asia/Tokyo"))

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz)

    monkeypatch.setattr(living_desk, "datetime", Clock)
    monkeypatch.setattr(living_desk.streams, "publish_space_event", lambda *_: None)
    monkeypatch.setattr(living_desk, "_renewal_cache", {"day": None, "at": 0.0, "items": []})
    sealer = Sealer(settings.seal_key.get_secret_value())
    cid = "dossier:new-task"

    def refs(key):
        return [{"kind": "due", "id": key, "label": "原件"}]

    async with pool.acquire() as conn:
        async def due():
            return (await living_desk.read_due_present(conn, sealer, now.date(), now_dt=now))["items"]

        async def mark(view, verdict, token=None):
            await living_desk.mark_card(conn, sealer, card_id=cid, verdict=verdict, today_d=now.date(),
                                        expected=(view["version"], view["updated_at"]), expected_mark_token=token)

        await conn.execute(
            """INSERT INTO manual_subscriptions(service,plan,amount,currency,period,next_renewal)
               VALUES ('同牌','旧甲',1,'JPY','month',$1), ('同牌','新乙',1,'JPY','month',$1)""",
            now.date() + timedelta(days=1),
        )
        a, b = [row["key"] for row in await due()]
        await living_desk.upsert_dossier(conn, sealer, slug="night-task", title="夜间甲", priority=20)
        await living_desk.upsert_dossier(conn, sealer, slug="new-task", title="早晨乙", priority=80, evidence_refs=refs(b))
        card = {"id": cid, "title": "夜间甲", "evidence_refs": refs(a),
                "action_payload": {"kind": "open_dossier", "slug": "night-task"}}
        await living_desk.update_desk_manifest(
            conn, sealer, manifest={"lead_compass": {"title": "夜里"}, "curated_cards": [card]},
            mode="evening", actor="nijika", today_d=now.date(),
        )
        await conn.execute("UPDATE desk_state SET created_at=$1 WHERE is_current", now)
        if night_done:
            await mark(await living_desk.get_desk_snapshot(conn, sealer, today_d=now.date()), "done")

        now += timedelta(hours=8)
        morning = await living_desk.get_desk_snapshot(conn, sealer, today_d=now.date())
        assert morning["manifest"]["lead_compass"]["evidence_refs"] == refs(b)
        assert [r["key"] for r in await due()] == ([b] if night_done else [a, b])
        await mark(morning, day_mark, morning["manifest"]["lead_compass"]["mark_token"])
        pulse = await nijika_bridge._build_pulse_header(conn, SimpleNamespace(sealer=sealer), now_dt=now)
        assert [r["key"] for r in await due()] == ([] if night_done else [a])
        assert "同牌 · 新乙" not in pulse and ("同牌 · 旧甲" in pulse) == (not night_done)
        assert await conn.fetchval("SELECT count(*) FROM manual_subscriptions WHERE active AND next_renewal=$1", now.date()) == 2

        # 仍用同卷宗改挂另一期，先前的卡片处理不能静默压掉新到期项。
        await conn.execute("UPDATE manual_subscriptions SET next_renewal=next_renewal+1 WHERE plan='新乙'")
        new_key = next(r["key"] for r in await due() if "新乙" in r["title"])
        assert new_key != b
        await living_desk.upsert_dossier(conn, sealer, slug="new-task", title="换期乙", evidence_refs=refs(new_key))
        assert new_key in {r["key"] for r in await due()}
