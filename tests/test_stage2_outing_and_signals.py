"""Stage 2 回归测试：地名丁目去门牌、Apple Pay occurred_at、EventKit 分代快照、端侧 OCR、手表 75s 书签、外出收口卡、地点别名与退款监控。"""

from __future__ import annotations

import json
import os
from datetime import date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import asyncpg
import pytest
import pytest_asyncio

from hakoniwa import connectors, db, events, life_outing, life_state, life_state_math, nijika_mcp, place_names
from hakoniwa.seal import Sealer

JST = ZoneInfo("Asia/Tokyo")
TEST_DSN = os.environ.get("HAKONIWA_TEST_DATABASE_URL", "")
_needs_pg = pytest.mark.skipif(not TEST_DSN, reason="需要 HAKONIWA_TEST_DATABASE_URL")


@pytest_asyncio.fixture
async def pg_pool():
    pool = await asyncpg.create_pool(TEST_DSN, min_size=1, max_size=4)
    async with pool.acquire() as conn:
        await conn.execute("DROP SCHEMA IF EXISTS public CASCADE; CREATE SCHEMA public;")
    await db.migrate(TEST_DSN)
    try:
        yield pool
    finally:
        await pool.close()


def _sealer() -> Sealer:
    return Sealer("MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY=")


def test_place_names_strips_banchi_after_chome_and_sleep_extra_split():
    assert place_names.name("和田1丁目3-14") == "和田1丁目"
    assert place_names.name("弥生町2-19-6") == "弥生町2丁目"
    assert place_names.name("西早稲田1-6-1") == "西早稲田1丁目"
    assert place_names.name("東京都新宿区和田1丁目3-14") == "東京都新宿区和田1丁目"

    # 回归 OCI 2026-11-21 跨段睡眠：凌晨整觉 + 当晚 20:30-22:06 另睡一段，绝不能拼成 01:31->22:06 20 小时跨度
    day = date(2026, 11, 21)
    segs = [
        {"start": datetime(2026, 11, 21, 1, 31, tzinfo=JST), "end": datetime(2026, 11, 21, 7, 15, tzinfo=JST), "asleep_hours": 5.73, "wake_date": day},
        {"start": datetime(2026, 11, 21, 19, 30, tzinfo=JST), "end": datetime(2026, 11, 21, 22, 6, tzinfo=JST), "asleep_hours": 2.6, "wake_date": day},
    ]
    sl, eps = life_state_math.classify_day_sleep(segs, day, JST)
    assert sl["bedtime_clock"] == "01:31"
    assert sl["wake_clock"] == "07:15"
    assert any(ep["kind"] == "sleep_extra" for ep in eps)


@_needs_pg
@pytest.mark.asyncio
async def test_eventkit_generational_snapshot_prevents_aba_and_truncation_delete(pg_pool):
    sealer = _sealer()
    async with pg_pool.acquire() as conn:
        # 第 1 代（A）：完整 1 块
        r1 = await life_outing.ingest_eventkit_snapshot(
            conn, sealer, kind="reminders",
            payload={"installation_id": "ios-test", "snapshot_seq": 1, "part": 0, "total": 1, "truncated": False, "items": [{"id": "r1", "done": False}]},
        )
        assert r1["complete"] is True and r1["active_count"] == 1

        # 第 2 代（B）：2 块只到第 0 块（不完整），不得清空第 1 代的 active_count
        r2_p0 = await life_outing.ingest_eventkit_snapshot(
            conn, sealer, kind="reminders",
            payload={"installation_id": "ios-test", "snapshot_seq": 2, "part": 0, "total": 2, "truncated": False, "items": [{"id": "r1", "done": True}]},
        )
        assert r2_p0["complete"] is False and r2_p0["active_count"] == 1

        # 第 2 代第 1 块补齐 -> 整体切换为 2 条
        r2_p1 = await life_outing.ingest_eventkit_snapshot(
            conn, sealer, kind="reminders",
            payload={"installation_id": "ios-test", "snapshot_seq": 2, "part": 1, "total": 2, "truncated": False, "items": [{"id": "r2", "done": False}]},
        )
        assert r2_p1["complete"] is True and r2_p1["active_count"] == 2

        # 第 3 代（回到 A 内容，且 truncated=True）：不得替换完整第 2 代
        r3_trunc = await life_outing.ingest_eventkit_snapshot(
            conn, sealer, kind="reminders",
            payload={"installation_id": "ios-test", "snapshot_seq": 3, "part": 0, "total": 1, "truncated": True, "items": [{"id": "r1", "done": False}]},
        )
        assert r3_trunc["truncated"] is True and r3_trunc["active_count"] == 2

        # 第 4 代（完整回到 A 内容）：正常生效
        r4 = await life_outing.ingest_eventkit_snapshot(
            conn, sealer, kind="reminders",
            payload={"installation_id": "ios-test", "snapshot_seq": 4, "part": 0, "total": 1, "truncated": False, "items": [{"id": "r1", "done": False}]},
        )
        assert r4["complete"] is True and r4["active_count"] == 1

        # 旧序重放被拒
        stale = await life_outing.ingest_eventkit_snapshot(
            conn, sealer, kind="reminders",
            payload={"installation_id": "ios-test", "snapshot_seq": 2, "part": 0, "total": 1, "truncated": False, "items": []},
        )
        assert stale["accepted"] is False


@_needs_pg
@pytest.mark.asyncio
async def test_photo_ocr_rejects_image_bytes_and_watch_bookmark_extracts_clip(pg_pool):
    sealer = _sealer()
    day = date(2026, 11, 26)
    async with pg_pool.acquire() as conn:
        with pytest.raises(ValueError, match="不收原图"):
            await life_outing.ingest_photo_ocr(
                conn, sealer,
                {"asset_id": "bad-1", "image_base64": "AAAA", "summary": "x"},
                JST,
            )

        ok = await life_outing.ingest_photo_ocr(
            conn, sealer,
            {
                "asset_id": "ok-rcp-1",
                "taken_at": "2026-11-26T14:25:00+09:00",
                "note_kind": "receipt",
                "confidence": 0.92,
                "merchant": "早稲田生協",
                "amount": 680,
                "currency": "JPY",
                "summary": "早稲田生協 / 合計 ¥680",
                "lines": ["早稲田生協", "合計 ¥680"],
            },
            JST,
        )
        assert ok["local_day"] == "2026-11-26"

        # 手表书签先到，此时尚无录音 -> pending
        bm = await life_outing.ingest_watch_bookmark(
            conn, sealer,
            {"id": "wbm-1", "recorded_at": "2026-11-26T14:12:00+09:00", "segment_id": "seg-1", "offset_sec": 120.0},
            JST,
        )
        assert bm["status"] == "pending"

        # 录音片段后到 -> recompute_day 自动回补 [-45s, +30s] 片段
        await conn.execute(
            """INSERT INTO day_recordings(client_id, device, started_at, ended_at, on_date, lang, transcript, flagged, created_by)
               VALUES ('seg-1', '手表', $1, $2, $3, 'zh-CN', $4, true, 'owner')""",
            datetime(2026, 11, 26, 14, 10, tzinfo=JST),
            datetime(2026, 11, 26, 14, 20, tzinfo=JST),
            day,
            sealer.seal("第一句开场\n老师说下周二提交实验报告\n顺便把对照实验补上\n最后总结结束"),
        )
        updated = await life_outing.refresh_pending_bookmarks(conn, sealer, day, JST)
        assert updated == 1
        caps = await life_outing.load_day_ocr_and_bookmarks(conn, sealer, day, JST)
        assert len(caps["photo_ocr"]) == 1
        assert caps["watch_bookmarks"][0]["status"] == "extracted"
        assert "提交实验报告" in caps["watch_bookmarks"][0]["clip"]


@_needs_pg
@pytest.mark.asyncio
async def test_outing_closure_revises_in_place_place_alias_and_apple_pay_refund(pg_pool):
    sealer = _sealer()
    day = date(2026, 11, 26)
    async with pg_pool.acquire() as conn:
        # 连续 3 天去「和田1丁目3-14」以触发 1 条常去地点命名建议
        for delta_d in (2, 1, 0):
            d = day - timedelta(days=delta_d)
            await conn.execute(
                """INSERT INTO place_visits(client_id, arrived_at, departed_at, on_date, name, area, created_by)
                   VALUES ($1, $2, $3, $4, $5, '', 'owner')""",
                f"v-wada-{delta_d}",
                datetime(d.year, d.month, d.day, 13, 30, tzinfo=JST),
                datetime(d.year, d.month, d.day, 15, 0, tzinfo=JST),
                d,
                sealer.seal("和田1丁目3-14"),
            )
        # 当天 15:40 回家 -> 外出 confirmed
        await conn.execute(
            """INSERT INTO place_visits(client_id, arrived_at, departed_at, on_date, name, area, created_by)
               VALUES ('v-home-back', $1, NULL, $2, $3, '', 'owner')""",
            datetime(2026, 11, 26, 15, 40, tzinfo=JST),
            day,
            sealer.seal("家"),
        )
        # 写入六路手机信号
        await events.ingest(
            conn, sealer, source="iphone", kind="battery_state",
            payload={"state": "unplugged", "detail": "level=98"}, actor="owner",
            occurred_at="2026-11-26T08:40:00+09:00",
        )
        # 第一次重算：产生 1 张外出收口卡（<=4 行）与 1 条常去地点别名建议
        p1 = await life_state.recompute_day(conn, sealer, day)
        st1 = await life_state.read_state(conn, sealer, day=day, now_dt=datetime(2026, 11, 26, 16, 0, tzinfo=JST))
        outings1 = [ep for ep in st1["episodes"] if ep["kind"] == "outing"]
        assert len(outings1) == 1
        assert outings1[0]["status"] == "confirmed"
        assert outings1[0]["revision"] == 1
        assert len(outings1[0]["payload"]["summary_lines"]) <= 4
        assert st1["now"]["phone_signals"]["first_unplug"] == "08:40"
        assert st1["now"]["place_suggestion"]["raw_label"] == "和田1丁目"

        # 迟到的 Apple Pay 消费落库（精确 occurred_at）：原地修订同一 outing 片段（revision 1 -> 2，不建第 2 张卡！）
        await connectors.ingest_apple_pay(
            conn, sealer,
            {"occurred_at": "2026-11-26T14:20:00+09:00", "card": "Visa", "merchant": "セブン-イレブン", "amount": "¥520"},
            "owner",
            datetime(2026, 11, 26, 14, 20, tzinfo=JST),
        )
        tx_occ = await conn.fetchval("SELECT occurred_at FROM transactions WHERE source='connector:apple-pay' LIMIT 1")
        assert tx_occ is not None
        await life_state.recompute_day(conn, sealer, day)
        st2 = await life_state.read_state(conn, sealer, day=day, now_dt=datetime(2026, 11, 26, 16, 5, tzinfo=JST))
        outings2 = [ep for ep in st2["episodes"] if ep["kind"] == "outing"]
        assert len(outings2) == 1
        assert outings2[0]["id"] == outings1[0]["id"]
        assert outings2[0]["revision"] == 2
        assert outings2[0]["payload"]["spend_jpy"] == 520.0

        # 确认常去地点别名 -> 写入 settings['review.place_anchors']，之后不再反复问
        alias_out = await life_outing.confirm_place_alias(conn, sealer, name="早稻田实验室", raw_label="和田1丁目", lat=35.709, lon=139.719)
        assert alias_out["anchor"]["name"] == "早稻田实验室"
        await life_state.recompute_day(conn, sealer, day)
        st3 = await life_state.read_state(conn, sealer, day=day, now_dt=datetime(2026, 11, 26, 16, 10, tzinfo=JST))
        assert st3["now"]["place_suggestion"] is None

        # Apple Pay 同额支出绝不误当退款，负金额退款（direction='收入'）进 _watch_receipts 自动命中！
        await connectors.ingest_apple_pay(
            conn, sealer,
            {"occurred_at": "2026-11-26T16:10:00+09:00", "card": "Visa", "merchant": "Refund Cafe", "amount": "¥1200"},
            "owner",
            datetime(2026, 11, 26, 16, 10, tzinfo=JST),
        )
        from hakoniwa.auth import Principal
        st_stub = SimpleNamespace(sealer=sealer, settings=SimpleNamespace(owner_handle="owner"))
        who_owner = Principal(name="owner", kind="owner", scopes=frozenset({"read", "write", "sealed", "admin"}))
        target = {
            "watch_kind": "refund",
            "watch_anchor": sealer.seal("ledger:applepay:Refund Cafe|1200|JPY"),
            "created_at": datetime(2026, 11, 26, 10, 0, tzinfo=JST),
        }
        hits_before = await nijika_mcp._watch_receipts(conn, st_stub, who_owner, target)
        assert hits_before == []

        await connectors.ingest_apple_pay(
            conn, sealer,
            {"occurred_at": "2026-11-26T16:15:00+09:00", "card": "Visa", "merchant": "Refund Cafe", "amount": "-¥1200"},
            "owner",
            datetime(2026, 11, 26, 16, 15, tzinfo=JST),
        )
        hits_after = await nijika_mcp._watch_receipts(conn, st_stub, who_owner, target)
        assert len(hits_after) == 1
        assert hits_after[0]["merchant"] == "Refund Cafe"
        assert Decimal(hits_after[0]["amount"]) == Decimal("1200")
        del p1
