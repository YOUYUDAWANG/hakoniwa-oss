"""CalDAV 对只读 Google 来源返回 403，本人的普通单次 Google 日程仍可改。"""

from __future__ import annotations

import base64
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
import pytest
from starlette.testclient import TestClient

from fakes import FakeHub, FakeNenrin
from hakoniwa import caldav, gcal, insight, loop, nenrin, server
from hakoniwa.seal import Sealer

JST = ZoneInfo("Asia/Tokyo")
OWNER_HEADERS = {"Cf-Access-Authenticated-User-Email": "owner@example.com"}
RECURRING = "从 Google 日历同步来的重复日程目前设为只读（暂不支持安全写回重复规则），请在 Google 日历中修改或删除"


def _setup(monkeypatch):
    fake = FakeNenrin()
    hub = FakeHub()
    real_nenrin = nenrin.NenrinClient
    real_loop = loop.LoopClient
    real_insight = insight.client
    monkeypatch.setattr(server, "NenrinClient", lambda s: real_nenrin(s, transport=httpx.MockTransport(fake.handler)))
    monkeypatch.setattr(loop, "LoopClient", lambda s: real_loop(s, transport=httpx.MockTransport(hub.handler)))
    monkeypatch.setattr(
        insight,
        "client",
        lambda st_cfg, transport=None, timeout=60.0: real_insight(
            st_cfg,
            transport=httpx.MockTransport(lambda req: httpx.Response(200, json={"items": [], "results": [], "content": ""})),
            timeout=timeout,
        ),
    )


def _ics(uid: str, summary: str, *, status: str = "CONFIRMED") -> str:
    return "\r\n".join([
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "BEGIN:VEVENT",
        f"UID:{uid}",
        "DTSTAMP:20261206T000000Z",
        "DTSTART;TZID=Asia/Tokyo:20261220T100000",
        "DTEND;TZID=Asia/Tokyo:20261220T110000",
        f"SUMMARY:{summary}",
        f"STATUS:{status}",
        "END:VEVENT",
        "END:VCALENDAR",
        "",
    ])


@pytest.mark.asyncio(loop_scope="session")
async def test_caldav_blocks_gcal_recurring_and_still_writes_a_single(pool, clean, settings, monkeypatch):
    _setup(monkeypatch)
    sealer = Sealer(settings.seal_key.get_secret_value())
    start = datetime(2026, 12, 20, 10, 0, tzinfo=JST)
    end = start + timedelta(hours=1)
    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO calendar_events(
                 id, account, calendar_id, event_id, status, summary, organizer_self,
                 start_at, end_at, all_day, source_kind, sync_state, uid,
                 gcal_recurring_event_id, gcal_original_start)
               VALUES ('me@example.com/primary/gcal-weekly', 'me@example.com', 'primary', 'gcal-weekly',
                       'confirmed', $1, true, $2, $3, false, 'gcal', 'synced', 'gcal-weekly',
                       'master', '2026-12-20T10:00:00+09:00')""",
            sealer.seal("每周"), start, end,
        )
        await conn.execute(
            """INSERT INTO calendar_events(
                 id, account, calendar_id, event_id, status, summary, organizer_self,
                 start_at, end_at, all_day, source_kind, sync_state, uid)
               VALUES ('me@example.com/primary/gcal-once', 'me@example.com', 'primary', 'gcal-once',
                       'confirmed', $1, true, $2, $3, false, 'gcal', 'synced', 'gcal-once')""",
            sealer.seal("单次"), start, end,
        )
        with pytest.raises(caldav.CalDAVForbiddenError, match="重复日程"):
            await caldav.save_owner_event(
                conn, sealer, uid="gcal-weekly", title="改掉", start_at=start, end_at=end, all_day=False, raw_ics=_ics("gcal-weekly", "改掉"),
            )
        with pytest.raises(caldav.CalDAVForbiddenError, match="重复日程"):
            await caldav.delete_owner_event(conn, sealer, uid="gcal-weekly")

    s = settings.model_copy(update={"dev_owner": True})
    with TestClient(server.build_app(s), client=("127.0.0.1", 5000)) as tc:
        origin = {**OWNER_HEADERS, "Origin": s.origin}
        token = tc.post("/api/space/calendar/caldav-token", headers=origin, json={"rotate": False}).json()["token"]
        basic = base64.b64encode(f"owner:{token}".encode()).decode()
        hdrs = {"Authorization": f"Basic {basic}", "Content-Type": "text/calendar; charset=utf-8"}
        weekly_href = "/dav/calendar/calendars/default/gcal-weekly.ics"
        once_href = "/dav/calendar/calendars/default/gcal-once.ics"

        put_week = tc.put(weekly_href, headers=hdrs, content=_ics("gcal-weekly", "从苹果改掉"))
        assert put_week.status_code == 403 and RECURRING in put_week.text
        cancel = tc.put(weekly_href, headers=hdrs, content=_ics("gcal-weekly", "每周", status="CANCELLED"))
        assert cancel.status_code == 403 and RECURRING in cancel.text
        deleted = tc.delete(weekly_href, headers=hdrs)
        assert deleted.status_code == 403 and RECURRING in deleted.text

        put_once = tc.put(once_href, headers=hdrs, content=_ics("gcal-once", "单次改过"))
        assert put_once.status_code == 204

    async with pool.acquire() as conn:
        weekly = await conn.fetchrow("SELECT status, summary, sync_state FROM calendar_events WHERE uid='gcal-weekly'")
        assert weekly["status"] == "confirmed" and weekly["sync_state"] == "synced"
        assert sealer.open(weekly["summary"]) == "每周"
        once = await conn.fetchrow("SELECT summary, status FROM calendar_events WHERE uid='gcal-once'")
        assert once["status"] == "confirmed" and sealer.open(once["summary"]) == "单次改过"
        assert gcal.readonly_reason(await conn.fetchrow("SELECT * FROM calendar_events WHERE uid='gcal-once'"), sealer) == ""


@pytest.mark.asyncio(loop_scope="session")
async def test_corrupt_raw_ics_blocks_save_and_preserves_ciphertext(pool, clean, settings):
    """W10 R-B1-09/10：raw_ics 密文损坏或 ICS 非法时，save_owner_event 拒绝退成单次保存且保留原密文与同步态。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    start = datetime(2026, 12, 20, 10, 0, tzinfo=JST)
    end = start + timedelta(hours=1)
    override_ics = "\r\n".join([
        "BEGIN:VCALENDAR", "VERSION:2.0", "BEGIN:VEVENT",
        "UID:corrupt-local", "RECURRENCE-ID;TZID=Asia/Tokyo:20261220T100000",
        "DTSTART;TZID=Asia/Tokyo:20261221T100000", "DTEND;TZID=Asia/Tokyo:20261221T110000",
        "SUMMARY:例外", "END:VEVENT", "END:VCALENDAR", "",
    ])
    bad_ics = "BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nUID:bad-local\r\nRRULE:FREQ=DAILY\r\nDTSTART:NOT_A_DATE\r\nEND:VEVENT\r\nEND:VCALENDAR"
    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO calendar_events(
                 id, account, calendar_id, event_id, status, summary, organizer_self,
                 start_at, end_at, all_day, source_kind, sync_state, uid, raw_ics)
               VALUES ('local/hakoniwa/corrupt-local', 'local', 'local', 'corrupt-local',
                       'confirmed', $1, true, $2, $3, false, 'local', 'local_only', 'corrupt-local', 'enc:v1:garbage')""",
            sealer.seal("损坏周期"), start, end,
        )
        # 1) 不传新 raw_ics（普通保存）、只传例外块、传完整单次 ICS、以及删除均拒绝
        with pytest.raises(caldav.CalDAVForbiddenError, match="数据损坏"):
            await caldav.save_owner_event(
                conn, sealer, rid="local/hakoniwa/corrupt-local", title="改标题", start_at=start, end_at=end, all_day=False,
            )
        with pytest.raises(caldav.CalDAVForbiddenError, match="数据损坏"):
            await caldav.save_owner_event(
                conn, sealer, uid="corrupt-local", title="例外", start_at=start, end_at=end, all_day=False,
                raw_ics=override_ics, source_kind="caldav", keep_row_fields=True,
            )
        with pytest.raises(caldav.CalDAVForbiddenError, match="数据损坏"):
            await caldav.save_owner_event(
                conn, sealer, uid="corrupt-local", title="完整单次覆盖", start_at=start, end_at=end, all_day=False,
                raw_ics=_ics("corrupt-local", "完整单次覆盖"), source_kind="caldav",
            )
        with pytest.raises(caldav.CalDAVForbiddenError, match="数据损坏"):
            await caldav.delete_owner_event(conn, sealer, uid="corrupt-local")
        row = await conn.fetchrow("SELECT status, raw_ics, sync_state FROM calendar_events WHERE id='local/hakoniwa/corrupt-local'")
        assert row["status"] == "confirmed" and row["raw_ics"] == "enc:v1:garbage" and row["sync_state"] == "local_only"

        # 2) 密文完好但 ICS 坏：同样拒绝
        await conn.execute(
            """INSERT INTO calendar_events(
                 id, account, calendar_id, event_id, status, summary, organizer_self,
                 start_at, end_at, all_day, source_kind, sync_state, uid, raw_ics)
               VALUES ('local/hakoniwa/bad-local', 'local', 'local', 'bad-local',
                       'confirmed', $1, true, $2, $3, false, 'local', 'local_only', 'bad-local', $4)""",
            sealer.seal("坏ICS"), start, end, sealer.seal(bad_ics),
        )
        with pytest.raises(caldav.CalDAVForbiddenError, match="数据损坏"):
            await caldav.save_owner_event(
                conn, sealer, rid="local/hakoniwa/bad-local", title="改标题", start_at=start, end_at=end, all_day=False,
            )


@pytest.mark.asyncio(loop_scope="session")
async def test_mixed_gcal_and_local_same_uid_returns_412_conflict(pool, clean, settings, monkeypatch):
    """W10 R-B1-16：同 UID 存在混合 gcal 实例与本地活跃行时，按 uid 写删抛 412 冲突，绝不猜最新一条。"""
    _setup(monkeypatch)
    sealer = Sealer(settings.seal_key.get_secret_value())
    start = datetime(2026, 12, 22, 10, 0, tzinfo=JST)
    end = start + timedelta(hours=1)
    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO calendar_events(
                 id, account, calendar_id, event_id, status, summary, organizer_self,
                 start_at, end_at, all_day, source_kind, sync_state, uid, seq)
               VALUES ('me@example.com/primary/mix-1', 'me@example.com', 'primary', 'mix-1',
                       'confirmed', $1, true, $2, $3, false, 'gcal', 'synced', 'shared-mix-uid', 10)""",
            sealer.seal("谷歌行"), start, end,
        )
        await conn.execute(
            """INSERT INTO calendar_events(
                 id, account, calendar_id, event_id, status, summary, organizer_self,
                 start_at, end_at, all_day, source_kind, sync_state, uid, seq)
               VALUES ('local/hakoniwa/mix-2', 'local', 'local', 'mix-2',
                       'confirmed', $1, true, $2, $3, false, 'local', 'local_only', 'shared-mix-uid', 20)""",
            sealer.seal("本地行"), start, end,
        )
        with pytest.raises(caldav.CalDAVConflictError):
            await caldav.save_owner_event(
                conn, sealer, uid="shared-mix-uid", title="撞车改", start_at=start, end_at=end, all_day=False,
                raw_ics=_ics("shared-mix-uid", "撞车改"), source_kind="caldav",
            )
        with pytest.raises(caldav.CalDAVConflictError):
            await caldav.delete_owner_event(conn, sealer, uid="shared-mix-uid")

    s = settings.model_copy(update={"dev_owner": True})
    with TestClient(server.build_app(s), client=("127.0.0.1", 5000)) as tc:
        origin = {**OWNER_HEADERS, "Origin": s.origin}
        token = tc.post("/api/space/calendar/caldav-token", headers=origin, json={"rotate": False}).json()["token"]
        basic = base64.b64encode(f"owner:{token}".encode()).decode()
        hdrs = {"Authorization": f"Basic {basic}", "Content-Type": "text/calendar; charset=utf-8"}
        href = "/dav/calendar/calendars/default/shared-mix-uid.ics"
        assert tc.put(href, headers=hdrs, content=_ics("shared-mix-uid", "撞车改")).status_code == 412
        assert tc.delete(href, headers=hdrs).status_code == 412
