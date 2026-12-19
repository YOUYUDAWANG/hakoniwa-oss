"""Wave 10 Batch 4 回归测试：
1. portrait.propose_from_history seen_at 锚定至最晚依据日记日期
2. day_techo_analytics.build_cross_day_patterns steps_bedtime 工作日/周末分层防混杂 + 例外计数
3. 音栖 4 层归因（generated / presented / chosen / played）与幂等 /api/music/recs/presented + radio_feedback
4. GET /api/music/taste 切至 taste_with_reach，以及 hakoniwa_nijika_music moment/avoid op
"""
from __future__ import annotations

import base64
import json
import os
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import asyncpg
import pytest

from hakoniwa import day_techo_analytics, music_history, music_recs, portrait
from hakoniwa.seal import Sealer

PG_DSN = os.environ.get("HAKONIWA_TEST_DATABASE_URL") or os.environ.get("TEST_PG_DSN") or ""
TZ = ZoneInfo("Asia/Tokyo")

pytestmark = pytest.mark.skipif(not PG_DSN, reason="需要 TEST_PG_DSN 指向真实 PG16")


def _new_sealer() -> Sealer:
    return Sealer(base64.b64encode(os.urandom(32)).decode("ascii"))


@pytest.fixture
async def pg_conn():
    conn = await asyncpg.connect(PG_DSN)
    tx = conn.transaction()
    await tx.start()
    try:
        yield conn
    finally:
        await tx.rollback()
        await conn.close()


async def _seed_life_days(conn: asyncpg.Connection, sealer: Sealer, days_data: dict[date, dict]):
    for d, feat in days_data.items():
        await conn.execute(
            """INSERT INTO life_days(local_day, tz_id, features_sealed)
               VALUES ($1, $2, $3)
               ON CONFLICT (local_day, tz_id) DO UPDATE SET features_sealed = EXCLUDED.features_sealed""",
            d, TZ.key, sealer.seal(json.dumps(feat, ensure_ascii=False)),
        )


@pytest.mark.asyncio
async def test_portrait_propose_from_history_anchors_seen_at_to_latest_evidence(pg_conn):
    sealer = _new_sealer()
    # 事务内隔离清空，避免前置测试用不同密钥遗留的行触发 listing 解密失败
    await pg_conn.execute("DELETE FROM portrait_items")
    await pg_conn.execute("DELETE FROM journal")
    d1 = date(2026, 9, 10)
    d2 = date(2026, 10, 20)
    today = date(2026, 12, 6)
    await pg_conn.execute(
        "INSERT INTO journal(on_date, body, created_by) VALUES ($1, $2, 'owner'), ($3, $4, 'owner')",
        d1, sealer.seal("今天重新整理了老专辑，越安静越容易专注"),
        d2, sealer.seal("晚上听着雨声写代码，还是安静的节奏最舒服"),
    )
    item = await portrait.propose_from_history(
        pg_conn,
        sealer,
        facet="drive",
        text="安静的环境更容易让他进入专注状态",
        quotes=[
            {"date": d1.isoformat(), "quote": "越安静越容易专注"},
            {"date": d2.isoformat(), "quote": "安静的节奏最舒服"},
        ],
        today=today,
    )
    assert item["seen_at"] == d2.isoformat()
    created_on = await pg_conn.fetchval("SELECT created_on FROM portrait_items WHERE id=$1", item["id"])
    assert created_on == today
    # 旧日记依据虽已早于 30 天，但提案刚提出（created_on=today），必须仍在列表可见且不被 expire 立即淘汰
    assert await portrait.expire(pg_conn, today) == 0
    listed_now = await portrait.listing(pg_conn, sealer, today)
    assert any(x["id"] == item["id"] for x in listed_now)
    # 超过提出日 30 天仍未确认时才过期
    listed_later = await portrait.listing(pg_conn, sealer, today + timedelta(days=31))
    assert not any(x["id"] == item["id"] for x in listed_later)


@pytest.mark.asyncio
async def test_steps_bedtime_rejects_pure_weekday_weekend_confounding(pg_conn):
    """工作日全出门早睡、周末全宅家晚睡：层内无对照样本，必须拒绝输出伪相关。"""
    sealer = _new_sealer()
    base = date(2026, 11, 2)  # 周一
    days_data = {}
    for off in range(14):
        d = base + timedelta(days=off)
        is_wknd = d.weekday() >= 5
        days_data[d] = {
            "metrics": {"steps": {"value": 1200 if is_wknd else 8500}},
            "sleep": {"bedtime_min": 150 if (d - timedelta(days=1)).weekday() >= 5 else 20},
        }
    await _seed_life_days(pg_conn, sealer, days_data)
    patterns = await day_techo_analytics.build_cross_day_patterns(
        pg_conn, sealer, base + timedelta(days=13), TZ, lookback_days=14,
    )
    assert not any(p["id"] == "steps_bedtime" for p in patterns)


@pytest.mark.asyncio
async def test_steps_bedtime_stratified_weekday_with_explicit_exceptions(pg_conn):
    """同一工作日层内对比出门 vs 宅家，能检出真差值并显式给出例外天数。"""
    sealer = _new_sealer()
    base = date(2026, 11, 2)  # 周一
    wd_plan = [
        (0, 8000, 0), (1, 7500, 10), (2, 9000, 15), (3, 6000, 20), (4, 7000, 140),
        (7, 1500, 100), (8, 1800, 110), (9, 1200, 115), (10, 1600, 120), (11, 1400, 125),
    ]
    days_data: dict[date, dict] = {}
    for off, steps, nxt_bed in wd_plan:
        d = base + timedelta(days=off)
        days_data.setdefault(d, {})["metrics"] = {"steps": {"value": steps}}
        days_data.setdefault(d + timedelta(days=1), {})["sleep"] = {"bedtime_min": nxt_bed}
    await _seed_life_days(pg_conn, sealer, days_data)
    patterns = await day_techo_analytics.build_cross_day_patterns(
        pg_conn, sealer, base + timedelta(days=13), TZ, lookback_days=14,
    )
    hit = next((p for p in patterns if p["id"] == "steps_bedtime"), None)
    assert hit is not None
    assert "早" in hit["text"]
    assert "同为工作日内对照" in hit["evidence"]
    assert "1 天例外" in hit["evidence"]


@pytest.mark.asyncio
async def test_steps_bedtime_rejects_opposite_direction_strata(pg_conn):
    """工作日出门早睡 90min、周末出门晚睡 90min：两层反向，拒绝合并。"""
    sealer = _new_sealer()
    base = date(2026, 11, 2)  # 周一
    plan = [
        (0, 8000, 0), (1, 8000, 10), (2, 1000, 100), (3, 1000, 100),
        (5, 8000, 140), (6, 8000, 150), (12, 1000, 40), (13, 1000, 50),
    ]
    days_data: dict[date, dict] = {}
    for off, steps, nxt_bed in plan:
        d = base + timedelta(days=off)
        days_data.setdefault(d, {})["metrics"] = {"steps": {"value": steps}}
        days_data.setdefault(d + timedelta(days=1), {})["sleep"] = {"bedtime_min": nxt_bed}
    await _seed_life_days(pg_conn, sealer, days_data)
    patterns = await day_techo_analytics.build_cross_day_patterns(
        pg_conn, sealer, base + timedelta(days=14), TZ, lookback_days=20,
    )
    assert not any(p["id"] == "steps_bedtime" for p in patterns)


@pytest.mark.asyncio
async def test_music_four_layer_attribution_and_moment_avoid(pg_conn):
    owner = "owner_w10_b4_test"
    batch = "b4-batch-001"
    songs = [
        {"id": "s1", "title": "Song 1", "artist": "Artist A", "routes": ["lib_artist"], "score": 0.9},
        {"id": "s2", "title": "Song 2", "artist": "Artist B", "routes": ["ytm_related"], "score": 0.8},
        {"id": "s3", "title": "Song 3", "artist": "Artist C", "routes": ["ne_daily"], "score": 0.7},
    ]
    await music_recs.log_picks(pg_conn, owner, batch, songs, surface="foryou_daily")

    s0 = await music_recs.surface_stats(pg_conn, owner)
    assert s0["foryou_daily"]["generated"] == 3
    assert s0["foryou_daily"]["picked"] == 3
    assert s0["foryou_daily"]["presented"] == 0
    assert s0["foryou_daily"]["chosen"] == 0

    m1 = await music_recs.mark_presented(pg_conn, owner, [{"batch": batch, "song_id": "s1"}, {"batch": batch, "song_id": "s2"}])
    m2 = await music_recs.mark_presented(pg_conn, owner, [{"batch": batch, "song_id": "s1"}])
    assert m1 == 2
    assert m2 == 0

    await music_history.record(pg_conn, owner, {
        "play_id": "11111111-1111-4111-8111-111111111111",
        "song": {"id": "s1", "title": "Song 1", "artist": "Artist A", "duration": 200},
        "listened": 195, "position": 198, "duration": 200, "reason": "ended",
        "queued_by": "user", "started_by": "user", "play_source": "foryou_daily", "rec_batch": batch,
    })
    await music_history.record(pg_conn, owner, {
        "play_id": "22222222-2222-4222-8222-222222222222",
        "song": {"id": "s2", "title": "Song 2", "artist": "Artist B", "duration": 200},
        "listened": 12, "position": 12, "duration": 200, "reason": "changed",
        "queued_by": "nijika", "started_by": "auto", "play_source": "radio_feedback", "rec_batch": batch,
    })
    saved_src = await pg_conn.fetchval("SELECT play_source FROM music_plays WHERE play_id='22222222-2222-4222-8222-222222222222'")
    assert saved_src == "radio_feedback"

    taste = await music_history.taste_with_reach(pg_conn, owner, TZ)
    surf = taste["by_surface"]["foryou_daily"]
    assert surf["generated"] == 3
    assert surf["presented"] == 2
    assert surf["chosen"] == 1
    assert surf["played"] == 2
    assert surf["finished"] == 1
    assert surf["skipped"] == 1

    now_dt = datetime(2026, 12, 6, 10, 0, tzinfo=timezone.utc)
    r_m = await music_history.nijika_moment_op(pg_conn, owner, action="cool", song_id="s1", title="Song 1", artist="Artist A", now=now_dt)
    assert r_m["ok"] and len(r_m["moments"]) == 1 and r_m["moments"][0]["kind"] == "cool"
    r_m2 = await music_history.nijika_moment_op(pg_conn, owner, action="off", song_id="s1", now=now_dt)
    assert r_m2["ok"] and r_m2["moments"] == []

    r_a = await music_history.nijika_avoid_op(pg_conn, owner, action="add", song_id="s2", title="Song 2", artist="Artist B")
    assert r_a["ok"] and r_a["avoided"] is True and any(x["id"] == "s2" for x in r_a["songs"])
    r_a2 = await music_history.nijika_avoid_op(pg_conn, owner, action="remove", song_id="s2")
    assert r_a2["ok"] and r_a2["avoided"] is False and not any(x["id"] == "s2" for x in r_a2["songs"])
