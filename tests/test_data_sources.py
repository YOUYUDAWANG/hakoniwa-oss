"""计划阶段 3.1：数据源登记表的守门。每一样采集的数据都要有她读得到的路，或者写明不给她读的理由。
现在读不到的几样在白名单里，补一样就从白名单里删一样；白名单只减不增（不要靠往里加名字过关）。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from starlette.testclient import TestClient

from hakoniwa import data_sources, server

# 她现在还读不到的（2026-11-16 起，计划 3.2 逐个补）。补上一样：在 data_sources.SOURCES 里写上 her=…，再从这里删掉
STILL_UNREADABLE: set[str] = set()   # 11-16 补齐：charges（财务汇总）、machines（设备汇总）、github（上下文的 github_7d）、photos（hakoniwa_list photos）


def test_every_source_has_a_way_for_her_or_a_reason():
    keys = [s.key for s in data_sources.SOURCES]
    assert len(keys) == len(set(keys)), "数据源的键重复了"
    unreadable = {s.key for s in data_sources.SOURCES if not s.her and not s.not_for_her}
    assert unreadable == STILL_UNREADABLE, (
        f"读不到的应该正好是白名单里这几样。多出来的：{sorted(unreadable - STILL_UNREADABLE)}（给她一条读的路，或写 not_for_her 理由）；"
        f"已经读得到、该从白名单删掉的：{sorted(STILL_UNREADABLE - unreadable)}")
    assert len(STILL_UNREADABLE) == 0, "白名单已经清空，只减不增：新数据源要么给她一条读的路，要么写 not_for_her 理由"
    for s in data_sources.SOURCES:
        assert not (s.her and s.not_for_her), f"{s.key}：给了读的路就不该再写不给的理由"
        assert bool(s.latest_sql) != bool(s.latest_fn), f"{s.key}：最近一条的时间要么写 SQL，要么从出处取，二选一"
        assert not s.latest_sql or s.latest_sql.lstrip().upper().startswith("SELECT"), s.key


@pytest.mark.asyncio(loop_scope="session")
async def test_status_says_ok_stale_or_empty(pool, clean, settings):
    now = datetime.now(timezone.utc)
    async with pool.acquire() as c:
        await c.execute("""INSERT INTO events(source, kind, external_id, hash, occurred_at, actor, payload)
                           VALUES ('mac-collector', 'activitywatch', 'aw-1', 'h1', $1, 'test', '{}'),
                                  ('github', 'push', 'gh-1', 'h2', $2, 'test', '{}')""", now - timedelta(minutes=20), now - timedelta(days=3))
        rows = {r["key"]: r for r in await data_sources.status(c, now)}
    assert rows["computer"]["state"] == "ok" and rows["computer"]["latest_at"]
    assert rows["github"]["state"] == "ok"            # 不按时间判的：有数据就算正常
    assert rows["mail"]["state"] == "empty" and rows["mail"]["latest_at"] is None
    async with pool.acquire() as c:
        await c.execute("UPDATE events SET occurred_at = occurred_at - interval '5 hours' WHERE kind='activitywatch'")
        rows = {r["key"]: r for r in await data_sources.status(c, now)}
    assert rows["computer"]["state"] == "stale" and rows["computer"]["stale_after_hours"] == 3.0
    assert rows["computer"]["her"].startswith("hakoniwa_nijika_context") and rows["obsidian"]["not_for_her"]


@pytest.mark.asyncio(loop_scope="session")
async def test_sources_endpoint_is_owner_only(pool, clean, settings):
    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True})), client=("127.0.0.1", 5000)) as tc:
        r = tc.get("/api/sources", headers={"Origin": settings.origin})
        assert r.status_code == 200, r.text
        assert {s["key"] for s in r.json()["sources"]} == {s.key for s in data_sources.SOURCES}


@pytest.mark.asyncio(loop_scope="session")
async def test_promise_and_goal_sources_notice_when_an_existing_record_changes(pool, clean, settings):
    """「她连着什么」那一页写的是「记下或结清约定时更新」「记目标或更新进度时更新」：
    把一条旧约定标成兑现、给旧目标记一笔进展以后，最近更新的时间要跟着动，不能只看新建时间。"""
    from hakoniwa import domains
    from hakoniwa.seal import Sealer
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        who = await domains.create(c, domains.COLLECTIONS["people"], {"name": "华维"}, sealer, "owner:test", "web")
        promise = await domains.create(c, domains.COLLECTIONS["promises"], {"person_id": who["id"], "what": "还相机"}, sealer, "owner:test", "web")
        goal = await domains.create(c, domains.COLLECTIONS["goals"], {"title": "跑完半马", "target_date": "2027-03-01"}, sealer, "owner:test", "web")
        # 这两条都是一个月前记下、之后没动过的
        await c.execute("UPDATE promises SET created_at = now() - interval '30 days', updated_at = now() - interval '30 days' WHERE id=$1", promise["id"])
        await c.execute("UPDATE goals SET created_at = now() - interval '30 days', updated_at = now() - interval '30 days' WHERE id=$1", goal["id"])
        before = {r["key"]: r["latest_at"] for r in await data_sources.status(c, datetime.now(timezone.utc))}
        assert days_ago(before["promises"]) >= 29 and days_ago(before["goals"]) >= 29
        await domains.update(c, domains.COLLECTIONS["promises"], promise["id"], {"done": True}, sealer, actor="owner:test")
        await domains.create(c, domains.COLLECTIONS["goal_logs"], {"goal_id": goal["id"], "note": "今天跑了 10 公里"}, sealer, "owner:test", "web")
        after = {r["key"]: r for r in await data_sources.status(c, datetime.now(timezone.utc))}
    assert days_ago(after["promises"]["latest_at"]) < 1, after["promises"]
    assert days_ago(after["goals"]["latest_at"]) < 1, after["goals"]
    assert after["promises"]["state"] == "ok" and after["goals"]["state"] == "ok"     # 这两样不按时间判旧，有数据就算正常


def days_ago(iso: str) -> float:
    return (datetime.now(timezone.utc) - datetime.fromisoformat(iso)).total_seconds() / 86400
