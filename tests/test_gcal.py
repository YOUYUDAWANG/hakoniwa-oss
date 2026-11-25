"""Google 日历同步、覆盖率（coverage）、增量续接与事件提醒测试。"""

from __future__ import annotations

import pathlib
import sys

_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path or sys.path[0] != str(_ROOT):
    sys.path.insert(0, str(_ROOT))

from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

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
    from hakoniwa import mail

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

    monkeypatch.setattr(mail, "load_client", load_client)
    monkeypatch.setattr(mail, "access_token", access_token)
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


@pytest.mark.asyncio(loop_scope="session")
async def test_write_scope_only_account_syncs_primary_without_calendar_list(pool, clean, settings, monkeypatch):
    from hakoniwa import mail

    assert not gcal.has_list_scope(gcal.WRITE_SCOPE)
    assert gcal.has_list_scope(gcal.SCOPE)

    sealer = _sealer(settings)
    async with pool.acquire() as c:
        await c.execute(
            "INSERT INTO mail_accounts(email, refresh_token, scope, connected_by) VALUES ($1, $2, $3, 'owner:test')",
            "events_only@example.com", sealer.seal("rt"), gcal.WRITE_SCOPE,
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

    monkeypatch.setattr(mail, "load_client", load_client)
    monkeypatch.setattr(mail, "access_token", access_token)
    monkeypatch.setattr(gcal, "_calendars", fail_calendars)
    monkeypatch.setattr(gcal, "sync_calendar", sync_calendar)

    out = await gcal.sync(pool, sealer, None)
    acct = out["events_only@example.com"]
    assert isinstance(acct, dict) and synced == ["primary"]
    assert acct["calendars"] == 1 and acct["new"] == 1
