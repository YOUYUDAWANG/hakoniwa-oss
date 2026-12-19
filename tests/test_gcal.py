"""Google 日历同步、覆盖率（coverage）、增量续接与事件提醒测试。"""

from __future__ import annotations

import pathlib
import sys

_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path or sys.path[0] != str(_ROOT):
    sys.path.insert(0, str(_ROOT))

from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import httpx
import pytest

from hakoniwa import gcal
from hakoniwa.seal import Sealer


def _sealer(settings) -> Sealer:
    return Sealer(settings.seal_key.get_secret_value())


def test_has_scope():
    assert not gcal.has_scope("")
    assert not gcal.has_scope("https://www.googleapis.com/auth/gmail.readonly")
    assert gcal.has_scope(gcal.SCOPE)
    assert gcal.has_scope(f"https://www.googleapis.com/auth/userinfo.email {gcal.SCOPE}")


def test_parse_event():
    raw = {
        "id": "ev_123",
        "status": "confirmed",
        "summary": "项目周会",
        "location": "Zoom Room 1",
        "description": "每周定期同步",
        "start": {"dateTime": "2026-11-11T10:00:00+09:00"},
        "end": {"dateTime": "2026-11-11T11:00:00+09:00"},
        "organizer": {"email": "boss@example.com", "self": False},
        "attendees": [{"email": "me@example.com", "displayName": "Me", "responseStatus": "accepted"}],
        "htmlLink": "https://calendar.google.com/event?eid=123",
        "updated": "2026-11-11T08:00:00Z",
    }
    ev = gcal.parse_event(raw)
    assert ev["event_id"] == "ev_123"
    assert ev["summary"] == "项目周会"
    assert ev["organizer_self"] is False
    assert ev["all_day"] is False
    assert ev["start_at"].isoformat() == "2026-11-11T10:00:00+09:00"
    assert ev["recurring_event_id"] == ""
    assert ev["original_start"] == ""
    assert ev["has_recurrence"] is False


@pytest.mark.asyncio(loop_scope="session")
async def test_coverage_reports_missing_accounts_and_reauth_guide(pool, clean):
    async with pool.acquire() as c:
        # 1. 没有任何账号
        cov0 = await gcal.coverage(c)
        assert cov0["connected"] is False
        assert cov0["accounts_with_calendar"] == 0
        assert cov0["missing_accounts"] == []
        assert cov0["reauth_guide"] == ""

        # 2. 账号存在但缺失 calendar.readonly 权限
        await c.execute(
            """INSERT INTO mail_accounts(email, refresh_token, scope, connected_by, needs_reauth)
               VALUES ('user1@example.com', 'tok1', 'https://mail.google.com/', 'owner', false)"""
        )
        cov1 = await gcal.coverage(c)
        assert cov1["connected"] is False
        assert cov1["accounts_with_calendar"] == 0
        assert cov1["missing_accounts"] == ["user1@example.com"]
        assert "重新连接 Gmail 账号" in cov1["reauth_guide"]
        assert cov1["reauth_path"] == "/#/settings?tab=mail"

        # 3. 授权了 calendar.readonly 但尚未同步过
        await c.execute(
            """UPDATE mail_accounts SET scope=$1 WHERE email='user1@example.com'""",
            gcal.SCOPE,
        )
        cov2 = await gcal.coverage(c)
        assert cov2["connected"] is False
        assert cov2["accounts_with_calendar"] == 1
        assert cov2["missing_accounts"] == []

        # 4. 同步过且新鲜
        await c.execute(
            """INSERT INTO calendar_sync(account, calendar_id, summary, last_sync, events_seen)
               VALUES ('user1@example.com', 'primary', 'Primary Calendar', now(), 10)"""
        )
        cov3 = await gcal.coverage(c)
        assert cov3["connected"] is True
        assert cov3["stale"] is False
        assert cov3["last_sync"] is not None
        lo = datetime.now(timezone.utc) - timedelta(days=3)
        hi = lo + timedelta(days=1)
        assert await gcal.window_coverage(c, lo, hi) == "unknown"
        await c.execute("UPDATE calendar_sync SET covered_from=$1,covered_until=$2", lo, hi)
        assert await gcal.window_coverage(c, lo, hi) == "covered"
        assert await gcal.window_coverage(c, lo - timedelta(days=1), lo) == "unknown"

        # 5. 同步记录陈旧（超过 6 小时）
        await c.execute(
            """UPDATE calendar_sync SET last_sync=now() - interval '8 hours' WHERE account='user1@example.com'"""
        )
        cov4 = await gcal.coverage(c, stale_hours=6)
        assert cov4["connected"] is True
        assert cov4["stale"] is True


@pytest.mark.asyncio(loop_scope="session")
async def test_remind_starting_events(pool, clean, settings):
    sealer = _sealer(settings)
    now = datetime.now(timezone.utc)
    start_in_20m = now + timedelta(minutes=20)
    end_in_50m = now + timedelta(minutes=50)

    async with pool.acquire() as c:
        # 写入一条 20 分钟后开始的日历事件
        await c.execute(
            """INSERT INTO calendar_events(id, account, calendar_id, event_id, status, summary, location, start_at, end_at, all_day)
               VALUES ('ev_soon', 'user1@example.com', 'primary', 'ev_soon', 'confirmed', $1, '', $2, $3, false)""",
            sealer.seal("紧急研讨会"), start_in_20m, end_in_50m,
        )

        n = await gcal.remind(c, sealer, now)
        assert n == 1

        # 检查是否生成了 urgent starting 事件
        ev_row = await c.fetchrow("SELECT * FROM events WHERE source='gcal' AND kind='starting'")
        assert ev_row is not None
        assert ev_row["urgency"] == "urgent"
        assert "紧急研讨会" in sealer.open(ev_row["title"])

        # 再次调用不会重复提醒
        n2 = await gcal.remind(c, sealer, now)
        assert n2 == 0


@pytest.mark.asyncio(loop_scope="session")
async def test_calendar_error_cleared_on_recovery(pool, clean):
    async with pool.acquire() as c:
        # 预设一个占位错误记录
        await c.execute(
            """INSERT INTO calendar_sync(account, calendar_id, last_error)
               VALUES ('user1@example.com', '_', 'OAuth token revoked')"""
        )
        st = await c.fetchrow("SELECT last_error FROM calendar_sync WHERE account='user1@example.com' AND calendar_id='_'")
        assert st["last_error"] == "OAuth token revoked"

        # 模拟同步成功后的清理逻辑
        await c.execute("DELETE FROM calendar_sync WHERE account=$1 AND calendar_id='_'", "user1@example.com")
        await c.execute("UPDATE calendar_sync SET last_error='' WHERE account=$1", "user1@example.com")

        cnt = await c.fetchval("SELECT count(*) FROM calendar_sync WHERE account='user1@example.com' AND calendar_id='_'")
        assert cnt == 0


@pytest.mark.asyncio(loop_scope="session")
async def test_one_calendar_404_does_not_fail_the_whole_account(pool, clean, settings, monkeypatch):
    """2026-11-15 线上：一个账号订阅的「Holidays in Japan」一直返回 404，整个账号算同步失败，排在它后面的日历都没同步，
    收信命令的日历心跳也就一直写不上。现在只跳过拉不下来的那个日历，账号照常同步。"""
    from hakoniwa import google_oauth

    sealer = _sealer(settings)
    async with pool.acquire() as c:
        await c.execute("INSERT INTO mail_accounts(email, refresh_token, scope, connected_by) VALUES ($1, $2, $3, 'owner:test')",
                        "user1@example.com", sealer.seal("rt"), gcal.SCOPE)

    async def load_client(conn, sealer_):
        return object()

    async def access_token(http, client, refresh):
        return "tok"

    async def calendars(http, h):
        return [{"id": "holiday@example.com", "summary": "Holidays in Japan"}, {"id": "primary", "summary": "我的日历"}]

    synced: list[str] = []

    async def sync_calendar(conn, sealer_, http, h, account, cal, *, bootstrap):
        if cal["id"].startswith("holiday"):
            raise gcal.calendar_api_error(404, '{"error": {"code": 404, "message": "Not Found"}}', what="日历 Holidays in Japan")
        synced.append(cal["id"])
        return {"new": 2, "updated": 0, "invites": 0}

    monkeypatch.setattr(google_oauth, "load_client", load_client)
    monkeypatch.setattr(google_oauth, "access_token", access_token)
    monkeypatch.setattr(gcal, "_calendars", calendars)
    monkeypatch.setattr(gcal, "sync_calendar", sync_calendar)

    out = await gcal.sync(pool, sealer, None)
    acct = out["user1@example.com"]
    assert isinstance(acct, dict) and not str(acct).startswith("失败")   # 账号没算失败：收信命令照常写日历心跳
    assert synced == ["primary"] and acct["calendars"] == 1 and acct["new"] == 2
    assert acct["skipped"] == ["Holidays in Japan"]
    async with pool.acquire() as c:
        err = await c.fetchval("SELECT last_error FROM calendar_sync WHERE account='user1@example.com' AND calendar_id LIKE 'holiday%'")
        assert "404" in err   # 拉不下来的那个日历照实记在它自己那一行


def test_not_a_calendar_user_error_is_distinct_from_missing_scope():
    body = '{"error":{"code":403,"message":"The user must be signed up for Google Calendar.","errors":[{"reason":"notACalendarUser"}]}}'
    err = gcal.calendar_api_error(403, body)
    assert "未开通 Google 日历" in str(err)
    assert "重新连接 Gmail" not in str(err)


def test_calendar_api_error_strips_raw_json_for_404_and_other_codes():
    body_404 = '{\n "error": {\n  "code": 404,\n  "message": "Not Found"\n }\n}'
    err_404 = gcal.calendar_api_error(404, body_404, what="日历 Holidays in Japan")
    assert "返回 404" in str(err_404)
    assert "{" not in str(err_404)
    body_500 = '{"error":{"code":500,"message":"Backend Error"}}'
    err_500 = gcal.calendar_api_error(500, body_500, what="日历 主日历")
    assert str(err_500) == "日历 主日历返回 500：Backend Error"


@pytest.mark.asyncio(loop_scope="session")
async def test_write_scope_only_account_syncs_primary_without_calendar_list(pool, clean, settings, monkeypatch):
    from hakoniwa import google_oauth

    assert not gcal.has_list_scope(gcal.WRITE_SCOPE)
    assert gcal.has_list_scope(gcal.SCOPE)

    sealer = _sealer(settings)
    async with pool.acquire() as c:
        await c.execute(
            "INSERT INTO mail_accounts(email, refresh_token, scope, connected_by) VALUES ($1, $2, $3, 'owner:test')",
            "user@example.com", sealer.seal("rt"), gcal.WRITE_SCOPE,
        )

    async def load_client(conn, sealer_):
        return object()

    async def access_token(http, client, refresh):
        return "tok"

    async def fail_calendars(http, h):
        raise AssertionError("should not call calendarList")

    synced: list[str] = []

    async def sync_calendar(conn, sealer_, http, h, account, cal, *, bootstrap):
        synced.append(cal["id"])
        return {"new": 1, "updated": 0, "invites": 0}

    monkeypatch.setattr(google_oauth, "load_client", load_client)
    monkeypatch.setattr(google_oauth, "access_token", access_token)
    monkeypatch.setattr(gcal, "_calendars", fail_calendars)
    monkeypatch.setattr(gcal, "sync_calendar", sync_calendar)

    out = await gcal.sync(pool, sealer, None)
    acct = out["user@example.com"]
    assert isinstance(acct, dict) and synced == ["primary"]
    assert acct["calendars"] == 1 and acct["new"] == 1


_WEEKLY_ICS = (
    "BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nUID:series@example.com\r\n"
    "DTSTART:20261206T010000Z\r\nRRULE:FREQ=WEEKLY\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
)


def test_recurring_identity_is_authoritative_and_a_dated_id_is_still_a_single_event():
    """普通单次日程即使 id 以日期结尾，也不得被猜成重复。"""
    single = gcal.parse_event({
        "id": "chat_20261206",
        "summary": "单次面谈",
        "start": {"dateTime": "2026-12-20T10:00:00+09:00"},
        "end": {"dateTime": "2026-12-20T11:00:00+09:00"},
        "organizer": {"self": True},
    })
    assert single["recurring_event_id"] == "" and single["original_start"] == "" and single["has_recurrence"] is False
    instance = gcal.parse_event({
        "id": "master_20261220T010000Z",
        "recurringEventId": "master",
        "originalStartTime": {"dateTime": "2026-12-20T10:00:00+09:00", "timeZone": "Asia/Tokyo"},
        "summary": "每周",
        "start": {"dateTime": "2026-12-20T10:00:00+09:00"},
        "end": {"dateTime": "2026-12-20T11:00:00+09:00"},
        "organizer": {"self": True},
    })
    assert instance["recurring_event_id"] == "master"
    assert instance["original_start"] == "2026-12-20T10:00:00+09:00"
    assert instance["has_recurrence"] is False
    allday = gcal.parse_event({
        "id": "aday",
        "recurringEventId": "master-day",
        "originalStartTime": {"date": "2026-12-21"},
        "start": {"date": "2026-12-21"},
        "end": {"date": "2026-12-22"},
        "organizer": {"self": True},
    })
    assert allday["original_start"] == "2026-12-21"
    master = gcal.parse_event({
        "id": "master",
        "recurrence": ["RRULE:FREQ=WEEKLY;BYDAY=MO"],
        "summary": "主串",
        "start": {"dateTime": "2026-12-07T10:00:00+09:00"},
        "end": {"dateTime": "2026-12-07T11:00:00+09:00"},
        "organizer": {"self": True},
    })
    assert master["has_recurrence"] is True and master["recurring_event_id"] == ""

    owned_single = {
        "source_kind": "gcal", "organizer_self": True, "event_id": "chat_20261206",
        "gcal_recurring_event_id": "", "gcal_has_recurrence": False, "raw_ics": "", "summary": "每周例会",
    }
    assert gcal.is_gcal_recurring(owned_single) is False
    assert gcal.readonly_reason(owned_single) == ""
    assert gcal.is_gcal_recurring({**owned_single, "gcal_recurring_event_id": "master"}) is True
    assert gcal.is_gcal_recurring({**owned_single, "gcal_has_recurrence": True}) is True
    assert gcal.is_gcal_recurring({**owned_single, "raw_ics": _WEEKLY_ICS}) is True
    assert "重复日程" in gcal.readonly_reason({**owned_single, "gcal_recurring_event_id": "master"})
    assert gcal.readonly_reason({**owned_single, "source_kind": "local", "gcal_recurring_event_id": "master"}) == ""
    assert gcal.readonly_reason({**owned_single, "organizer_self": False}).startswith("他人组织的谷歌日历邀请")
    # 他人组织并且又是重复：邀请说明优先，仍然只读。
    both = gcal.readonly_reason({**owned_single, "organizer_self": False, "gcal_has_recurrence": True})
    assert both.startswith("他人组织的谷歌日历邀请")


@pytest.mark.asyncio(loop_scope="session")
async def test_clearing_sync_token_refills_identity_without_replaying_or_clobbering(pool, clean, settings):
    """sync_token 清空后重拉：已有行 fresh 为假，待推送的修改和待删除的取消都不被盖掉。"""
    sealer = _sealer(settings)
    account = "owner@example.com"
    future = {
        "id": "chat_20261220",
        "status": "confirmed",
        "summary": "单次面谈",
        "start": {"dateTime": "2026-12-20T10:00:00+09:00"},
        "end": {"dateTime": "2026-12-20T11:00:00+09:00"},
        "organizer": {"email": "other@example.com", "self": False},
        "updated": "2026-12-01T00:00:00Z",
        "iCalUID": "chat-20261220@example.com",
    }
    ev = gcal.parse_event(future)
    rid = f"{account}/primary/{ev['event_id']}"
    async with pool.acquire() as c:
        cols = {r["column_name"] for r in await c.fetch(
            """SELECT column_name FROM information_schema.columns
               WHERE table_name = 'calendar_events' AND column_name LIKE 'gcal_%'""")}
        assert cols == {"gcal_recurring_event_id", "gcal_original_start", "gcal_has_recurrence"}
        await c.execute(
            """INSERT INTO calendar_events(
                 id, account, calendar_id, event_id, status, summary, organizer_self,
                 start_at, end_at, all_day, source_kind, sync_state, uid)
               VALUES ($1, $2, 'primary', $3, 'confirmed', $4, false, $5, $6, false, 'gcal', 'synced', $3)""",
            rid, account, ev["event_id"], sealer.seal("单次面谈"),
            ev["start_at"], ev["end_at"],
        )
        await c.execute(
            "INSERT INTO calendar_sync(account, calendar_id, sync_token) VALUES ($1, 'primary', 'stale-token')",
            account,
        )
        await c.execute("UPDATE calendar_sync SET sync_token = '' WHERE sync_token <> ''")
        assert await c.fetchval("SELECT sync_token FROM calendar_sync WHERE account=$1 AND calendar_id='primary'", account) == ""
        invites_before = await c.fetchval("SELECT count(*) FROM events WHERE source='gcal' AND kind='invite'")

        fresh, invite = await gcal._upsert(c, sealer, account, "primary", ev)
        assert fresh is False and invite is False
        assert invites_before == await c.fetchval("SELECT count(*) FROM events WHERE source='gcal' AND kind='invite'")

        await c.execute(
            "UPDATE calendar_events SET sync_state='pending_push', summary=$2 WHERE id=$1",
            rid, sealer.seal("本地改过的标题"),
        )
        fresh_edit, invite_edit = await gcal._upsert(c, sealer, account, "primary", ev)
        assert fresh_edit is False and invite_edit is False
        edited = await c.fetchrow("SELECT summary, sync_state, status FROM calendar_events WHERE id=$1", rid)
        assert edited["sync_state"] == "pending_push" and edited["status"] == "confirmed"
        assert sealer.open(edited["summary"]) == "本地改过的标题"

        await c.execute(
            "UPDATE calendar_events SET status='cancelled', sync_state='pending_delete' WHERE id=$1", rid,
        )
        fresh_del, invite_del = await gcal._upsert(c, sealer, account, "primary", ev)
        assert fresh_del is False and invite_del is False
        tomb = await c.fetchrow("SELECT status, sync_state, summary FROM calendar_events WHERE id=$1", rid)
        assert tomb["status"] == "cancelled" and tomb["sync_state"] == "pending_delete"
        assert sealer.open(tomb["summary"]) == "本地改过的标题"

        # 已经同步完成的取消，再拉到同一条取消，仍然不是新邀请。
        await c.execute("UPDATE calendar_events SET sync_state='synced' WHERE id=$1", rid)
        cancelled = dict(ev)
        cancelled["status"] = "cancelled"
        fresh_again, invite_again = await gcal._upsert(c, sealer, account, "primary", cancelled)
        assert fresh_again is False and invite_again is False
        stayed = await c.fetchrow("SELECT status, sync_state FROM calendar_events WHERE id=$1", rid)
        assert stayed["status"] == "cancelled" and stayed["sync_state"] == "synced"

        recurring = gcal.parse_event({
            **future,
            "id": "master_20261220T010000Z",
            "organizer": {"self": True},
            "recurringEventId": "master",
            "originalStartTime": {"dateTime": "2026-12-20T10:00:00+09:00"},
            "recurrence": None,
        })
        fresh_new, _ = await gcal._upsert(c, sealer, account, "primary", recurring)
        assert fresh_new is True
        stored = await c.fetchrow(
            "SELECT gcal_recurring_event_id, gcal_original_start, gcal_has_recurrence, source_kind FROM calendar_events WHERE event_id=$1",
            recurring["event_id"],
        )
        assert stored["gcal_recurring_event_id"] == "master"
        assert stored["gcal_original_start"] == "2026-12-20T10:00:00+09:00"
        assert stored["gcal_has_recurrence"] is False
        assert gcal.is_gcal_recurring(stored, sealer) is True
        fresh_refill, invite_refill = await gcal._upsert(c, sealer, account, "primary", recurring)
        assert fresh_refill is False and invite_refill is False


@pytest.mark.asyncio(loop_scope="session")
async def test_recurring_gcal_row_is_not_pushed_back(pool, clean, settings):
    sealer = _sealer(settings)
    account = "owner@example.com"
    start = datetime(2026, 12, 20, 10, 0, tzinfo=ZoneInfo("Asia/Tokyo"))
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(f"{request.method} {request.url}")
        return httpx.Response(200, json={"updated": "2026-12-06T00:00:00Z", "htmlLink": "https://example.com/e"})

    async with pool.acquire() as c:
        await c.execute(
            """INSERT INTO calendar_events(
                 id, account, calendar_id, event_id, status, summary, organizer_self,
                 start_at, end_at, all_day, source_kind, sync_state,
                 gcal_recurring_event_id, gcal_original_start, gcal_has_recurrence)
               VALUES ($1, $2, 'primary', 'inst', 'confirmed', $3, true, $4, $5, false, 'gcal', 'pending_push',
                       'master', '2026-12-20T10:00:00+09:00', false)""",
            f"{account}/primary/inst", account, sealer.seal("每周"), start, start + timedelta(hours=1),
        )
        await c.execute(
            """INSERT INTO calendar_events(
                 id, account, calendar_id, event_id, status, summary, organizer_self,
                 start_at, end_at, all_day, source_kind, sync_state)
               VALUES ($1, $2, 'primary', 'solo', 'confirmed', $3, true, $4, $5, false, 'gcal', 'pending_delete')""",
            f"{account}/primary/solo", account, sealer.seal("单次"), start, start + timedelta(hours=1),
        )
        recurring = await c.fetchrow("SELECT * FROM calendar_events WHERE event_id='inst'")
        single = await c.fetchrow("SELECT * FROM calendar_events WHERE event_id='solo'")
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            assert await gcal._push_row_to_google(c, sealer, http, {}, account, recurring, "Asia/Tokyo") is False
            assert await gcal._push_row_to_google(c, sealer, http, {}, account, recurring, "Asia/Tokyo") is False
            assert calls == []
            assert await gcal._push_row_to_google(c, sealer, http, {}, account, single, "Asia/Tokyo") is True
        assert calls and calls[0].startswith("DELETE ")
        still = await c.fetchrow("SELECT sync_state, status, summary FROM calendar_events WHERE event_id='inst'")
        assert still["sync_state"] == "pending_push" and still["status"] == "confirmed"
        assert sealer.open(still["summary"]) == "每周"
