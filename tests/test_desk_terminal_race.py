"""同版同卡跨端同时操作：收起不撤销已完成事实（年轮 ref）。"""

import asyncio

import pytest

from hakoniwa import living_desk
from hakoniwa.seal import Sealer
from tests.test_desk_marks import TODAY, _her_desk


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("legacy_first", [False, True], ids=["modern-legacy", "legacy-modern"])
@pytest.mark.parametrize("first,second", [("done", "hide"), ("hide", "done"), ("done", "done"), ("hide", "hide")])
async def test_same_card_conflicting_writes(pool, clean, settings, monkeypatch, legacy_first, first, second):
    sealer = Sealer(settings.seal_key.get_secret_value())
    events = []
    monkeypatch.setattr(living_desk.streams, "publish_space_event", lambda name, data: events.append(name))
    async with pool.acquire() as a, pool.acquire() as b:
        desk = await _her_desk(a, sealer)
        events.clear()
        expected = (desk["version"], desk["updated_at"])
        mark_sql = "SELECT verdict, created_at FROM desk_card_marks WHERE card_id = 'lead-compass'"
        dossier_sql = "SELECT status, updated_at FROM dossiers WHERE slug = 'ship-stand'"

        async def mark(conn, verdict, legacy):
            return await living_desk.mark_card(
                conn, sealer, card_id="lead-compass", verdict=verdict, today_d=TODAY,
                expected=None if legacy else expected,
            )

        # 第一端持有未提交的标记，确认第二端已被它阻塞，再放行；不靠睡眠猜写入顺序。
        async with asyncio.timeout(10), asyncio.TaskGroup() as group:
            async with a.transaction():
                initial = await mark(a, first, legacy_first)
                first_mark = await a.fetchrow(mark_sql)
                first_dossier = await a.fetchrow(dossier_sql)
                pending = group.create_task(mark(b, second, not legacy_first))
                while not await a.fetchval("SELECT pg_backend_pid() = ANY(pg_blocking_pids($1))", b.get_server_pid()):
                    await asyncio.sleep(0.01)

        assert all(reply["manifest"]["lead_compass"] is None for reply in (initial, pending.result()))
        assert first_mark["verdict"] == first
        assert first_dossier["status"] == ("resolved" if first == "done" else "active")
        (final_mark,) = await a.fetch(mark_sql)
        final_dossier = await a.fetchrow(dossier_sql)
        completed = "done" in (first, second)
        assert final_mark["verdict"] == ("done" if completed else "hide")
        assert final_dossier["status"] == ("resolved" if completed else "active")
        upgrade = first == "hide" and second == "done"
        if upgrade:
            assert final_mark["created_at"] > first_mark["created_at"]
        else:
            assert (final_mark, final_dossier) == (first_mark, first_dossier)
        assert events == ["desk_patch"] * (2 if upgrade else 1)


@pytest.mark.asyncio(loop_scope="session")
async def test_late_hide_then_done_retry_cannot_close_reopened_dossier(pool, clean, settings, monkeypatch):
    sealer = Sealer(settings.seal_key.get_secret_value())
    events = []
    monkeypatch.setattr(living_desk.streams, "publish_space_event", lambda name, data: events.append(name))
    async with pool.acquire() as conn:
        desk = await _her_desk(conn, sealer)
        expected = (desk["version"], desk["updated_at"])
        events.clear()

        async def mark(verdict, displayed=None):
            await living_desk.mark_card(conn, sealer, card_id="lead-compass", verdict=verdict,
                                        today_d=TODAY, expected=displayed)

        await mark("done", expected)
        assert (await living_desk.get_dossier(conn, sealer, "ship-stand"))["status"] == "resolved"
        reopened = await living_desk.upsert_dossier(conn, sealer, slug="ship-stand", title="补寄一件", status="active")

        # 迟到的另一端收起，不能让重试的同一笔「完成」再次结案。
        await mark("hide")
        await mark("done", expected)
        assert await living_desk.get_dossier(conn, sealer, "ship-stand") == reopened
        assert events == ["desk_patch"]
