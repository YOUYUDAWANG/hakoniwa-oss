"""Google Calendar 主事件/例外只读影子同步与对账测试（Wave 10 Batch 5）。"""
from __future__ import annotations

import base64
import json
import os
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import asyncpg
import httpx
import pytest

from hakoniwa import db, gcal, gcal_shadow
from hakoniwa.seal import Sealer

PG_DSN = os.environ.get("HAKONIWA_TEST_DATABASE_URL") or os.environ.get("TEST_PG_DSN") or ""
TOKYO = ZoneInfo("Asia/Tokyo")

pytestmark = pytest.mark.skipif(not PG_DSN, reason="需要 HAKONIWA_TEST_DATABASE_URL / TEST_PG_DSN 指向真实 PG16")


def _sealer() -> Sealer:
    return Sealer(base64.b64encode(os.urandom(32)).decode("ascii"))


@pytest.fixture
async def pg_conn():
    await db.migrate(PG_DSN)
    conn = await asyncpg.connect(PG_DSN)
    tx = conn.transaction()
    await tx.start()
    try:
        yield conn
    finally:
        await tx.rollback()
        await conn.close()


@pytest.mark.asyncio
async def test_shadow_sync_token_isolation_410_tombstone_and_zero_mutation_on_calendar_events(pg_conn):
    sealer = _sealer()
    account = "shadow_user@example.com"
    cal_id = "primary"
    # 预先写入主实例流游标与一条事件，证明影子同步绝不改它们
    await pg_conn.execute(
        """INSERT INTO calendar_sync(account, calendar_id, summary, sync_token, last_sync, last_error, events_seen)
           VALUES ($1, $2, 's', 'inst-token-keep', now(), '', 1)""",
        account, cal_id,
    )
    await pg_conn.execute(
        """INSERT INTO calendar_gcal_master_sync(account, calendar_id, sync_token)
           VALUES ($1, $2, 'stale-shadow-token')""",
        account, cal_id,
    )

    calls: list[dict[str, str]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        q = dict(req.url.params)
        calls.append(q)
        if q.get("syncToken") == "stale-shadow-token":
            return httpx.Response(410, text="Sync token is no longer valid")
        return httpx.Response(200, json={
            "items": [
                {
                    "id": "m_weekly",
                    "iCalUID": "user@example.com",
                    "etag": "\"etag-m1\"",
                    "sequence": 2,
                    "status": "confirmed",
                    "summary": "周会",
                    "start": {"dateTime": "2026-12-07T10:00:00+09:00", "timeZone": "Asia/Tokyo"},
                    "end": {"dateTime": "2026-12-07T11:00:00+09:00", "timeZone": "Asia/Tokyo"},
                    "recurrence": ["RRULE:FREQ=WEEKLY;COUNT=4"],
                },
                {
                    "id": "m_weekly_20261214T010000Z",
                    "recurringEventId": "m_weekly",
                    "iCalUID": "user@example.com",
                    "etag": "\"etag-c1\"",
                    "sequence": 3,
                    "status": "cancelled",
                    "originalStartTime": {"dateTime": "2026-12-14T10:00:00+09:00", "timeZone": "Asia/Tokyo"},
                },
                {
                    "id": "single_ignore",
                    "status": "confirmed",
                    "summary": "普通单次",
                    "start": {"dateTime": "2026-12-08T12:00:00+09:00"},
                    "end": {"dateTime": "2026-12-08T13:00:00+09:00"},
                },
            ],
            "nextSyncToken": "shadow-tok-2",
        })

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        res = await gcal_shadow.sync_master_shadow(pg_conn, sealer, http, {"Authorization": "Bearer x"}, account, {"id": cal_id})

    assert res == {"series": 1, "instances": 1, "reset": 1}
    assert len(calls) == 2
    assert calls[0]["singleEvents"] == "false"
    assert calls[0]["showDeleted"] == "true"
    assert "timeMin" not in calls[1] and "timeMax" not in calls[1]

    # 主流 calendar_sync 丝毫未动
    inst_tok = await pg_conn.fetchval("SELECT sync_token FROM calendar_sync WHERE account=$1 AND calendar_id=$2", account, cal_id)
    assert inst_tok == "inst-token-keep"
    ev_cnt = await pg_conn.fetchval("SELECT count(*) FROM calendar_events WHERE account=$1", account)
    assert ev_cnt == 0

    # 影子游标与墓碑均准确保存
    sh_tok = await pg_conn.fetchval("SELECT sync_token FROM calendar_gcal_master_sync WHERE account=$1 AND calendar_id=$2", account, cal_id)
    assert sh_tok == "shadow-tok-2"
    exc_row = await pg_conn.fetchrow(
        "SELECT status, orig_start_kind, orig_start_value, orig_start_tz FROM calendar_gcal_instances WHERE account=$1 AND event_id=$2",
        account, "m_weekly_20261214T010000Z",
    )
    assert exc_row["status"] == "cancelled"
    assert exc_row["orig_start_kind"] == "dateTime"
    assert exc_row["orig_start_tz"] == "Asia/Tokyo"


@pytest.mark.asyncio
async def test_shadow_reconcile_match_mismatch_unsupported_and_decrypt_failed(pg_conn):
    sealer = _sealer()
    account = "reconcile@example.com"
    cal_id = "primary"
    win_from = datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc)
    win_until = datetime(2027, 1, 10, 0, 0, tzinfo=timezone.utc)

    # 1. 构造 4 次周会，第 2 次取消，第 3 次改时间（14:00） -> 有效实例：Dec 7 10:00, Dec 21 14:00, Dec 28 10:00
    master = {
        "id": "m1",
        "iCalUID": "m1@example.com",
        "status": "confirmed",
        "summary": "周例会",
        "start": {"dateTime": "2026-12-07T10:00:00+09:00", "timeZone": "Asia/Tokyo"},
        "end": {"dateTime": "2026-12-07T11:00:00+09:00", "timeZone": "Asia/Tokyo"},
        "recurrence": ["RRULE:FREQ=WEEKLY;COUNT=4"],
    }
    exc_cancel = {
        "id": "m1_20261214T010000Z",
        "recurringEventId": "m1",
        "status": "cancelled",
        "originalStartTime": {"dateTime": "2026-12-14T10:00:00+09:00", "timeZone": "Asia/Tokyo"},
    }
    exc_move = {
        "id": "m1_20261221T010000Z",
        "recurringEventId": "m1",
        "status": "confirmed",
        "summary": "周例会（推迟）",
        "originalStartTime": {"dateTime": "2026-12-21T10:00:00+09:00", "timeZone": "Asia/Tokyo"},
        "start": {"dateTime": "2026-12-21T14:00:00+09:00", "timeZone": "Asia/Tokyo"},
        "end": {"dateTime": "2026-12-21T15:00:00+09:00", "timeZone": "Asia/Tokyo"},
    }
    await pg_conn.execute(
        """INSERT INTO calendar_gcal_series(account, calendar_id, master_event_id, ical_uid, status, recurrence_lines, start_tz, remote_resource)
           VALUES ($1,$2,'m1','m1@example.com','confirmed',$3::jsonb,'Asia/Tokyo',$4)""",
        account, cal_id, json.dumps(master["recurrence"]), sealer.seal(json.dumps(master)),
    )
    for ex in (exc_cancel, exc_move):
        await pg_conn.execute(
            """INSERT INTO calendar_gcal_instances(account, calendar_id, event_id, master_event_id, status, remote_resource)
               VALUES ($1,$2,$3,'m1',$4,$5)""",
            account, cal_id, ex["id"], ex["status"], sealer.seal(json.dumps(ex)),
        )

    # 先只写 2 条到 calendar_events -> 应报 mismatch（缺 Dec 28）
    for eid, st_iso, en_iso in [
        ("m1_1", "2026-12-07T10:00:00+09:00", "2026-12-07T11:00:00+09:00"),
        ("m1_3", "2026-12-21T14:00:00+09:00", "2026-12-21T15:00:00+09:00"),
    ]:
        await pg_conn.execute(
            """INSERT INTO calendar_events(id, account, calendar_id, event_id, uid, gcal_recurring_event_id, summary, start_at, end_at, all_day, status)
               VALUES ($1,$2,$3,$4,'m1@example.com','m1','s',$5,$6,false,'confirmed')""",
            f"sh:{eid}", account, cal_id, eid, datetime.fromisoformat(st_iso), datetime.fromisoformat(en_iso),
        )
    r_mis = await gcal_shadow.reconcile_series(pg_conn, sealer, account, cal_id, "m1", window_from=win_from, window_until=win_until)
    assert r_mis["status"] == "mismatch"
    assert r_mis["expected_count"] == 3 and r_mis["actual_count"] == 2
    assert len(r_mis["diff"]["missing_in_instance_stream"]) == 1

    # 补上 Dec 28 -> 应报 match
    await pg_conn.execute(
        """INSERT INTO calendar_events(id, account, calendar_id, event_id, uid, gcal_recurring_event_id, summary, start_at, end_at, all_day, status)
           VALUES ('sh:m1_4',$1,$2,'m1_4','m1@example.com','m1','s',$3,$4,false,'confirmed')""",
        account, cal_id, datetime.fromisoformat("2026-12-28T10:00:00+09:00"), datetime.fromisoformat("2026-12-28T11:00:00+09:00"),
    )
    r_ok = await gcal_shadow.reconcile_series(pg_conn, sealer, account, cal_id, "m1", window_from=win_from, window_until=win_until)
    assert r_ok["status"] == "match"
    assert r_ok["expected_count"] == 3 and r_ok["actual_count"] == 3

    # 2. 损坏密文 -> decrypt_failed（绝不静默吞错或改写 calendar_events）
    await pg_conn.execute(
        """INSERT INTO calendar_gcal_series(account, calendar_id, master_event_id, remote_resource)
           VALUES ($1,$2,'m_bad','enc:v1:corrupted')""",
        account, cal_id,
    )
    r_bad = await gcal_shadow.reconcile_series(pg_conn, sealer, account, cal_id, "m_bad", window_from=win_from, window_until=win_until)
    assert r_bad["status"] == "decrypt_failed"

    # 3. 不支持的复杂规则（如 FREQ=HOURLY）-> unsupported
    m_unsup = {
        "id": "m_unsup",
        "iCalUID": "user@example.com",
        "status": "confirmed",
        "summary": "每小时提醒",
        "start": {"dateTime": "2026-12-07T10:00:00+09:00", "timeZone": "Asia/Tokyo"},
        "end": {"dateTime": "2026-12-07T10:30:00+09:00", "timeZone": "Asia/Tokyo"},
        "recurrence": ["RRULE:FREQ=HOURLY;COUNT=3"],
    }
    await pg_conn.execute(
        """INSERT INTO calendar_gcal_series(account, calendar_id, master_event_id, remote_resource)
           VALUES ($1,$2,'m_unsup',$3)""",
        account, cal_id, sealer.seal(json.dumps(m_unsup)),
    )
    r_un = await gcal_shadow.reconcile_series(pg_conn, sealer, account, cal_id, "m_unsup", window_from=win_from, window_until=win_until)
    assert r_un["status"] == "unsupported"


@pytest.mark.asyncio
async def test_shadow_reconcile_invalid_tag_does_not_abort_scan_sydney_all_day_and_cancelled_master(pg_conn):
    """复现并回归 Qwen4-Max 审出的两处阻塞问题 + 取消主事件墓碑语义。"""
    sealer = _sealer()
    other_sealer = _sealer()
    account = "edge_reconcile@example.com"
    cal_id = "primary"
    win_from = datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc)
    win_until = datetime(2026, 12, 25, 0, 0, tzinfo=timezone.utc)

    # 1. 合法格式但不同密钥加密的密文 -> 触发真实 AES-GCM InvalidTag，按字母序排在最前面
    await pg_conn.execute(
        """INSERT INTO calendar_gcal_series(account, calendar_id, master_event_id, remote_resource)
           VALUES ($1,$2,'a_bad_key',$3)""",
        account, cal_id, other_sealer.seal(json.dumps({"id": "a_bad_key"})),
    )

    # 2. 东于东京时区（Australia/Sydney UTC+11）的全天周重复事件 -> 必须精确 match，不能折成前一天
    sydney_tz = ZoneInfo("Australia/Sydney")
    sydney_master = {
        "id": "b_sydney_allday",
        "iCalUID": "sydney@example.com",
        "status": "confirmed",
        "summary": "悉尼全天周报",
        "start": {"date": "2026-12-07", "timeZone": "Australia/Sydney"},
        "end": {"date": "2026-12-08", "timeZone": "Australia/Sydney"},
        "recurrence": ["RRULE:FREQ=WEEKLY;COUNT=2"],
    }
    await pg_conn.execute(
        """INSERT INTO calendar_gcal_series(account, calendar_id, master_event_id, ical_uid, status, recurrence_lines, start_tz, remote_resource)
           VALUES ($1,$2,'b_sydney_allday','sydney@example.com','confirmed',$3::jsonb,'Australia/Sydney',$4)""",
        account, cal_id, json.dumps(sydney_master["recurrence"]), sealer.seal(json.dumps(sydney_master)),
    )
    for eid, d_str in [("syd_1", "2026-12-07"), ("syd_2", "2026-12-14")]:
        st = datetime.fromisoformat(f"{d_str}T00:00:00").replace(tzinfo=sydney_tz)
        en = datetime.fromisoformat(f"{d_str}T23:59:59").replace(tzinfo=sydney_tz)
        await pg_conn.execute(
            """INSERT INTO calendar_events(id, account, calendar_id, event_id, uid, gcal_recurring_event_id, summary, start_at, end_at, all_day, status)
               VALUES ($1,$2,$3,$4,'sydney@example.com','b_sydney_allday','s',$5,$6,true,'confirmed')""",
            f"sh:{eid}", account, cal_id, eid, st, en,
        )

    # 3. 已取消主事件增量墓碑（无 start/recurrence）-> 应落 match 而非 unsupported
    await pg_conn.execute(
        """INSERT INTO calendar_gcal_series(account, calendar_id, master_event_id, status, remote_resource)
           VALUES ($1,$2,'c_cancelled','cancelled',$3)""",
        account, cal_id, sealer.seal(json.dumps({"id": "c_cancelled", "status": "cancelled"})),
    )

    # 扫描整个日历：a_bad_key 报 decrypt_failed，绝不中断后续 b_sydney_allday 与 c_cancelled
    r_bad = await gcal_shadow.reconcile_series(pg_conn, sealer, account, cal_id, "a_bad_key", window_from=win_from, window_until=win_until)
    assert r_bad["status"] == "decrypt_failed"
    r_syd = await gcal_shadow.reconcile_series(pg_conn, sealer, account, cal_id, "b_sydney_allday", window_from=win_from, window_until=win_until)
    assert r_syd["status"] == "match", r_syd
    assert r_syd["expected_count"] == 2 and r_syd["actual_count"] == 2
    r_can = await gcal_shadow.reconcile_series(pg_conn, sealer, account, cal_id, "c_cancelled", window_from=win_from, window_until=win_until)
    assert r_can["status"] == "match"

    # 整日历扫描也必须走完全部 3 条不抛异常
    summary = await gcal_shadow.reconcile_calendar_shadow(pg_conn, sealer, account, cal_id)
    assert summary["decrypt_failed"] == 1
    assert summary["match"] >= 1
