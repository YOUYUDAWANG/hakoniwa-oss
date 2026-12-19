"""手摆和次晨合成的同 ID 不同卷宗，按实际展示的事项各自处理（ref）。"""

import asyncio
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from hakoniwa import living_desk as desk
from hakoniwa.seal import Sealer

JST = ZoneInfo("Asia/Tokyo")
NIGHT = datetime.now(JST).replace(hour=23, minute=40, second=0, microsecond=0) - timedelta(days=1)
DAY = NIGHT + timedelta(hours=8)
CID = "dossier:new-task"


async def _mark(conn, sealer, view, verdict, when=DAY):
    return await desk.mark_card(
        conn, sealer, today_d=when.date(), card_id=CID, verdict=verdict,
        expected=(view["version"], view["updated_at"]),
    )


async def _prepare(conn, sealer, monkeypatch, verdict, *, with_previous=False):
    class Clock(datetime):
        at = NIGHT

        @classmethod
        def now(cls, tz=None):
            return cls.at.astimezone(tz)

    monkeypatch.setattr(desk, "datetime", Clock)
    monkeypatch.setattr(desk.streams, "publish_space_event", lambda *_: None)
    if with_previous:
        await desk.update_desk_manifest(conn, sealer, today_d=NIGHT.date(), manifest={"lead_compass": {"title": "起点"}})
    for slug, title, priority in [("top", "保留的主卡", 90), ("new-task", "早晨乙", 80), ("night-task", "夜间甲", 20)]:
        await desk.upsert_dossier(conn, sealer, slug=slug, title=title, priority=priority)
    await desk.update_desk_manifest(
        conn, sealer, mode="evening", today_d=NIGHT.date(),
        manifest={"lead_compass": {"title": "昨夜主卡"}, "curated_cards": [
            {"id": CID, "title": "夜间甲", "action_payload": {"kind": "open_dossier", "slug": "night-task"}},
        ]},
    )
    await conn.execute("UPDATE desk_state SET created_at=$1 WHERE is_current", NIGHT)
    night = await desk.get_desk_snapshot(conn, sealer, today_d=NIGHT.date())
    assert not night["overnight_replaced"]
    await _mark(conn, sealer, night, verdict, NIGHT)
    # 数据库时钟不跟随 Python 夹具，把昨晚那条标记也对齐到昨晚。
    await conn.execute("UPDATE desk_card_marks SET created_at=$1 WHERE card_id=$2", NIGHT, CID)
    (old,) = await desk.recent_marks(conn, sealer)
    assert (old["title"], old["he"]) == ("夜间甲", "做完了" if verdict == "done" else "收起了")
    Clock.at = DAY
    morning = await desk.get_desk_snapshot(conn, sealer, today_d=DAY.date())
    assert morning["overnight_replaced"] and morning["version"] == night["version"]
    return night, old, morning


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("first,second", [("done", "hide"), ("hide", "done")])
async def test_distinct_morning_mark_and_late_night_retry(pool, clean, settings, monkeypatch, first, second):
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        night, old, morning = await _prepare(conn, sealer, monkeypatch, first)
        assert "早晨乙" not in morning["marked_titles"]
        assert any(c["id"] == CID and c["title"] == "早晨乙" for c in morning["manifest"]["curated_cards"])
        after = await _mark(conn, sealer, morning, second)
        assert not any(c["id"] == CID for c in after["manifest"]["curated_cards"])
        history = await desk.recent_marks(conn, sealer)
        assert len(history) == 2 and old in history
        assert any(m["title"] == "早晨乙" and m["he"] == ("做完了" if second == "done" else "收起了") for m in history)
        await _mark(conn, sealer, morning, second)
        with pytest.raises(ValueError):
            await _mark(conn, sealer, night, "done")
        assert await desk.recent_marks(conn, sealer) == history
        for slug, action in [("night-task", first), ("new-task", second)]:
            assert (await desk.get_dossier(conn, sealer, slug))["status"] == ("resolved" if action == "done" else "active")


@pytest.mark.asyncio(loop_scope="session")
async def test_concurrent_morning_mark_then_version_reuse(pool, clean, settings, monkeypatch):
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as a, pool.acquire() as b:
        _, old, morning = await _prepare(a, sealer, monkeypatch, "hide", with_previous=True)
        # 另一端的完成被尚未提交的收起拦住；升级的是乙，不是甲。
        async with asyncio.timeout(10), asyncio.TaskGroup() as group:
            async with a.transaction():
                await _mark(a, sealer, morning, "hide")
                pending = group.create_task(_mark(b, sealer, morning, "done"))
                while not pending.done() and not await a.fetchval(
                    "SELECT pg_backend_pid() = ANY(pg_blocking_pids($1))", b.get_server_pid()
                ):
                    await asyncio.sleep(0.01)
                assert not pending.done(), "第二端未命中第一端持有的同一张卡"
        history = await desk.recent_marks(a, sealer)
        assert old in history and len(history) == 2
        assert any(m["title"] == "早晨乙" and m["he"] == "做完了" for m in history)
        assert (await desk.get_dossier(a, sealer, "night-task"))["status"] == "active"
        assert (await desk.get_dossier(a, sealer, "new-task"))["status"] == "resolved"

        await desk.rollback_desk(a, sealer, today_d=DAY.date())
        reused = await desk.update_desk_manifest(
            a, sealer, today_d=DAY.date(), mode="morning",
            manifest={"lead_compass": {"id": CID, "title": "重用版号丙", "dossier_slug": "top"}},
        )
        assert reused["version"] == morning["version"] and reused["manifest"]["lead_compass"]["title"] == "重用版号丙"
        with pytest.raises(ValueError):
            await _mark(b, sealer, morning, "done")
        assert (await desk.get_dossier(a, sealer, "top"))["status"] == "active"
        assert await desk.recent_marks(a, sealer) == history
        await _mark(a, sealer, reused, "done")
        assert (await desk.get_dossier(a, sealer, "top"))["status"] == "resolved"
        assert (await desk.recent_marks(a, sealer))[1:] == history


@pytest.mark.asyncio(loop_scope="session")
async def test_mark_api_rejects_internal_key_and_keeps_public_id_usable(pool, clean, settings, monkeypatch):
    from starlette.testclient import TestClient

    from hakoniwa import server

    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        _, old, morning = await _prepare(conn, sealer, monkeypatch, "done")
        await _mark(conn, sealer, morning, "hide")
        key = await conn.fetchval("SELECT card_id FROM desk_card_marks WHERE verdict='hide'")
        assert key and key != CID
        before = await desk.recent_marks(conn, sealer)
        assert len(before) == 2 and {row["card_id"] for row in before} == {CID}

    app = server.build_app(settings.model_copy(update={"dev_owner": True, "background_loops": False}))
    path = "/api/space/desk/mark"
    body = {"verdict": "done", "expected_version": morning["version"], "expected_updated_at": morning["updated_at"]}
    with TestClient(app, client=("127.0.0.1", 5000), headers={"Origin": settings.origin}) as client:
        assert client.post(path, json={**body, "card_id": key}).status_code == 409
        assert await desk.recent_marks(pool, sealer) == before
        assert (await desk.get_dossier(pool, sealer, "new-task"))["status"] == "active"

        assert client.post(path, json={**body, "card_id": CID}).status_code == 200
        after = await desk.recent_marks(pool, sealer)
        assert old in after and len(after) == 2
        assert all(row["card_id"] == CID and row["he"] == "做完了" for row in after)
        assert (await desk.get_dossier(pool, sealer, "new-task"))["status"] == "resolved"
