"""Wave 8 只读绕过回归：本地推上去后变成重复、窗口期待推送、邮件回复、整批事务。"""

from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
import pytest
from starlette.testclient import TestClient

from fakes import FakeHub, FakeNenrin
from hakoniwa import caldav, gcal, insight, loop, mailbox, nenrin, server
from hakoniwa.seal import Sealer

JST = ZoneInfo("Asia/Tokyo")
OWNER = {"Cf-Access-Authenticated-User-Email": "owner@example.com"}
ACCOUNT = "owner@example.com"
RECURRING = "重复日程"
WRITE_SCOPE = "https://www.googleapis.com/auth/calendar.events"
SEND_SCOPE = "https://www.googleapis.com/auth/gmail.send"


def _sealer(settings) -> Sealer:
    return Sealer(settings.seal_key.get_secret_value())


def _setup(monkeypatch):
    fake, hub = FakeNenrin(), FakeHub()
    real_nenrin, real_loop, real_insight = nenrin.NenrinClient, loop.LoopClient, insight.client
    monkeypatch.setattr(server, "NenrinClient", lambda s: real_nenrin(s, transport=httpx.MockTransport(fake.handler)))
    monkeypatch.setattr(loop, "LoopClient", lambda s: real_loop(s, transport=httpx.MockTransport(hub.handler)))
    monkeypatch.setattr(
        insight, "client",
        lambda st_cfg, transport=None, timeout=60.0: real_insight(
            st_cfg,
            transport=httpx.MockTransport(lambda req: httpx.Response(200, json={"items": [], "results": [], "content": ""})),
            timeout=timeout,
        ),
    )


def _google(calls: list[tuple[str, str]]):
    seq = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if "oauth2" in str(request.url) or path == "/token":
            return httpx.Response(200, json={"access_token": "fake", "expires_in": 3600, "token_type": "Bearer"})
        calls.append((request.method, path))
        if request.method == "POST" and path.endswith("/events"):
            seq["n"] += 1
            return httpx.Response(200, json={"id": f"evt{seq['n']}", "updated": "2026-12-06T00:00:00Z", "htmlLink": "https://example.test/e"})
        if request.method in ("PATCH", "PUT"):
            return httpx.Response(200, json={"updated": "2026-12-06T01:00:00Z", "htmlLink": "https://example.test/e"})
        if request.method == "DELETE":
            return httpx.Response(204)
        return httpx.Response(200, json={"items": [], "nextSyncToken": "tok"})

    return handler


def _event(eid: str, **extra) -> dict:
    base = {
        "id": eid, "status": "confirmed", "summary": "远端原文",
        "start": {"dateTime": "2026-12-21T10:00:00+09:00"},
        "end": {"dateTime": "2026-12-21T11:00:00+09:00"},
        "organizer": {"self": True, "email": ACCOUNT},
        "updated": "2026-12-06T00:00:00Z",
        "iCalUID": f"{eid}@example.test",
    }
    base.update(extra)
    return base


async def _writable(conn, sealer: Sealer) -> None:
    await conn.execute(
        """INSERT INTO mail_accounts(email, refresh_token, scope, connected_by)
           VALUES ($1, $2, $3, 'owner')
           ON CONFLICT (email) DO UPDATE SET refresh_token=EXCLUDED.refresh_token, scope=EXCLUDED.scope, needs_reauth=false""",
        ACCOUNT, sealer.seal("refresh"), f"https://mail.google.com/ {WRITE_SCOPE} {SEND_SCOPE}",
    )
    await conn.execute(
        """INSERT INTO settings(key, value, updated_by) VALUES ('mail.google_client_id', '1234-probe.apps.googleusercontent.com', 'test')
           ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value"""
    )
    await conn.execute(
        """INSERT INTO settings(key, value, updated_by) VALUES ('mail.google_client_secret', $1, 'test')
           ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value""",
        sealer.seal("secret"),
    )


def test_identity_does_not_mark_local_caldav_or_mail_as_google():
    """邮件邀请、纯本地、Apple 日历不能被认成 Google；推上去之后的重复才只读。"""
    weekly = (
        "BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nUID:m\r\nDTSTART:20261206T010000Z\r\n"
        "RRULE:FREQ=WEEKLY\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
    )
    mail_row = {
        "source_kind": "local", "account": ACCOUNT, "calendar_id": "mail_ics",
        "organizer_self": False, "gcal_has_recurrence": True, "gcal_recurring_event_id": "m", "raw_ics": weekly,
    }
    assert gcal._is_google_backed(mail_row) is False
    assert gcal.readonly_reason(mail_row) == ""
    assert gcal.is_gcal_recurring(mail_row) is False
    local = {"source_kind": "local", "account": "local", "calendar_id": "hakoniwa", "organizer_self": True, "gcal_has_recurrence": True, "raw_ics": weekly}
    assert gcal.readonly_reason(local) == ""
    dav = {"source_kind": "caldav", "account": "caldav", "calendar_id": "default", "organizer_self": True, "raw_ics": weekly}
    assert gcal.readonly_reason(dav) == ""
    pushed = {
        "source_kind": "local", "account": ACCOUNT, "calendar_id": "primary", "organizer_self": True,
        "gcal_recurring_event_id": "", "gcal_has_recurrence": True, "raw_ics": "", "event_id": "chat_20261220",
    }
    assert "重复日程" in gcal.readonly_reason(pushed)
    single = {**pushed, "gcal_has_recurrence": False, "gcal_recurring_event_id": ""}
    assert gcal.is_gcal_recurring(single) is False
    assert gcal.readonly_reason(single) == ""
    invited = {**pushed, "organizer_self": False}
    assert gcal.readonly_reason(invited).startswith("他人组织的谷歌日历邀请")


@pytest.mark.asyncio(loop_scope="session")
async def test_local_event_pushed_then_made_recurring_cannot_be_written_back(pool, clean, settings, monkeypatch):
    """本地新建、推到 Google、在 Google 上改成重复之后，箱庭里改和删都是 403，也不再发远端请求。本人的普通单次仍可改可删。"""
    _setup(monkeypatch)
    sealer = _sealer(settings)
    calls: list[tuple[str, str]] = []
    transport = httpx.MockTransport(_google(calls))
    monkeypatch.setattr(server.state, "google_transport", transport, raising=False)
    async with pool.acquire() as conn:
        await _writable(conn, sealer)
        async with httpx.AsyncClient(transport=transport) as http:
            _, _, done = await gcal.write_local(conn, sealer, {"title": "本地建的日程", "date": "2026-12-21", "time": "10:00", "end": "11:00"})
            row = await conn.fetchrow("SELECT * FROM calendar_events WHERE id=$1", done["id"])
            assert await gcal._push_row_to_google(conn, sealer, http, {}, ACCOUNT, row, "Asia/Tokyo") is True
            pushed = await conn.fetchrow("SELECT * FROM calendar_events WHERE source_kind='local' AND status <> 'cancelled' ORDER BY seq DESC LIMIT 1")
            eid = pushed["event_id"]
            await gcal._upsert(conn, sealer, ACCOUNT, "primary", gcal.parse_event(_event(eid, recurrence=["RRULE:FREQ=WEEKLY"])))
            recurring = await conn.fetchrow("SELECT * FROM calendar_events WHERE id=$1", f"{ACCOUNT}/primary/{eid}")
            assert recurring["source_kind"] == "local"
            assert recurring["gcal_has_recurrence"] is True
            assert "重复日程" in gcal.readonly_reason(recurring, sealer)

            _, _, solo_done = await gcal.write_local(conn, sealer, {"title": "本人的单次", "date": "2026-12-22", "time": "10:00", "end": "11:00"})
            solo_row = await conn.fetchrow("SELECT * FROM calendar_events WHERE id=$1", solo_done["id"])
            assert await gcal._push_row_to_google(conn, sealer, http, {}, ACCOUNT, solo_row, "Asia/Tokyo") is True
            solo = await conn.fetchrow(
                "SELECT * FROM calendar_events WHERE source_kind='local' AND gcal_has_recurrence=false AND status <> 'cancelled' ORDER BY seq DESC LIMIT 1"
            )
            assert gcal.readonly_reason(solo, sealer) == ""

    before = (recurring["summary"], recurring["status"], recurring["start_at"])
    calls.clear()
    s = settings.model_copy(update={"dev_owner": True})
    with TestClient(server.build_app(s), client=("127.0.0.1", 5000)) as tc:
        origin = {**OWNER, "Origin": s.origin}
        blocked = tc.patch("/api/space/calendar/events", headers=origin, json={
            "id": recurring["id"], "title": "不该写回去", "date": "2026-12-21", "start_time": "10:00", "end_time": "11:00",
        })
        assert blocked.status_code == 403
        assert blocked.json()["error"] == "readonly_source"
        assert RECURRING in blocked.json()["detail"]
        blocked_del = tc.delete(f"/api/space/calendar/events?id={recurring['id']}", headers=origin)
        assert blocked_del.status_code == 403
        assert all(method != "PATCH" and method != "DELETE" for method, _path in calls)

        changed = tc.patch("/api/space/calendar/events", headers=origin, json={
            "id": solo["id"], "title": "单次改过", "date": "2026-12-22", "start_time": "10:00", "end_time": "11:00",
        })
        assert changed.status_code == 200
        assert changed.json()["event"]["title"] == "单次改过"
        removed = tc.delete(f"/api/space/calendar/events?id={solo['id']}", headers=origin)
        assert removed.status_code == 200

    async with pool.acquire() as conn:
        stayed = await conn.fetchrow("SELECT summary, status, start_at FROM calendar_events WHERE id=$1", recurring["id"])
        assert stayed["summary"] == before[0] and stayed["status"] == before[1] and stayed["start_at"] == before[2]
        gone = await conn.fetchrow("SELECT status FROM calendar_events WHERE id=$1", solo["id"])
        assert gone["status"] == "cancelled"


@pytest.mark.asyncio(loop_scope="session")
async def test_pending_push_refill_keeps_local_edit_and_does_not_write_google(pool, clean, settings):
    """窗口期改过的旧行，重拉只回填三列身份，不冲掉待推内容和状态；随后回推被拦住，也不再挂着反复试。"""
    sealer = _sealer(settings)
    start = datetime(2026, 12, 20, 10, 0, tzinfo=JST)
    rid = f"{ACCOUNT}/primary/old_inst"
    calls: list[tuple[str, str]] = []
    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO calendar_events(
                 id, account, calendar_id, event_id, status, summary, organizer_self,
                 start_at, end_at, all_day, source_kind, sync_state, uid)
               VALUES ($1, $2, 'primary', 'old_inst', 'confirmed', $3, true, $4, $5, false, 'gcal', 'pending_push', 'old-uid@example.test')""",
            rid, ACCOUNT, sealer.seal("窗口期改过"), start, start + timedelta(hours=1),
        )
        ev = gcal.parse_event(_event(
            "old_inst", recurringEventId="old-master",
            originalStartTime={"dateTime": "2026-12-20T10:00:00+09:00"},
            iCalUID="old-uid@example.test", summary="远端原文",
        ))
        fresh, invite = await gcal._upsert(conn, sealer, ACCOUNT, "primary", ev)
        assert fresh is False and invite is False
        row = await conn.fetchrow("SELECT * FROM calendar_events WHERE id=$1", rid)
        assert row["sync_state"] == "pending_push" and row["status"] == "confirmed"
        assert sealer.open(row["summary"]) == "窗口期改过"
        assert row["gcal_recurring_event_id"] == "old-master"
        assert row["gcal_original_start"] == "2026-12-20T10:00:00+09:00"
        assert row["gcal_has_recurrence"] is False
        assert gcal.is_gcal_recurring(row, sealer) is True
        async with httpx.AsyncClient(transport=httpx.MockTransport(_google(calls))) as http:
            assert await gcal._push_row_to_google(conn, sealer, http, {}, ACCOUNT, row, "Asia/Tokyo") is False
        assert calls == []
        settled = await conn.fetchrow("SELECT sync_state, status, summary FROM calendar_events WHERE id=$1", rid)
        assert settled["sync_state"] == "pending_push" and settled["status"] == "confirmed"
        assert sealer.open(settled["summary"]) == "窗口期改过"

        # 待删除的重复实例同样不能发出单次删除。
        del_id = f"{ACCOUNT}/primary/old_del"
        await conn.execute(
            """INSERT INTO calendar_events(
                 id, account, calendar_id, event_id, status, summary, organizer_self,
                 start_at, end_at, all_day, source_kind, sync_state, uid)
               VALUES ($1, $2, 'primary', 'old_del', 'cancelled', $3, true, $4, $5, false, 'gcal', 'pending_delete', 'old-del@example.test')""",
            del_id, ACCOUNT, sealer.seal("想删掉"), start, start + timedelta(hours=1),
        )
        del_ev = gcal.parse_event(_event("old_del", recurringEventId="old-master-2", originalStartTime={"dateTime": "2026-12-20T10:00:00+09:00"}))
        await gcal._upsert(conn, sealer, ACCOUNT, "primary", del_ev)
        deleting = await conn.fetchrow("SELECT * FROM calendar_events WHERE id=$1", del_id)
        assert deleting["sync_state"] == "pending_delete" and deleting["status"] == "cancelled"
        assert deleting["gcal_recurring_event_id"] == "old-master-2"
        calls.clear()
        async with httpx.AsyncClient(transport=httpx.MockTransport(_google(calls))) as http:
            assert await gcal._push_row_to_google(conn, sealer, http, {}, ACCOUNT, deleting, "Asia/Tokyo") is False
        assert calls == []
        still_del = await conn.fetchrow("SELECT status, sync_state FROM calendar_events WHERE id=$1", del_id)
        assert still_del["status"] == "cancelled" and still_del["sync_state"] == "pending_delete"


@pytest.mark.asyncio(loop_scope="session")
async def test_sync_learns_recurrence_before_flushing_a_pending_google_row(pool, clean, settings):
    """真实同步先拉取再冲刷已在 Google 上的行，窗口期的重复日程不会先被 PATCH。"""
    sealer = _sealer(settings)
    start = datetime(2026, 12, 20, 10, 0, tzinfo=JST)
    rid = f"{ACCOUNT}/primary/win_inst"
    calls: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if "oauth2" in str(request.url):
            return httpx.Response(200, json={"access_token": "fake", "expires_in": 3600, "token_type": "Bearer"})
        calls.append((request.method, request.url.path))
        if request.method == "GET" and request.url.path.endswith("/events"):
            return httpx.Response(200, json={
                "items": [_event(
                    "win_inst", summary="远端原文", recurringEventId="win-master",
                    originalStartTime={"dateTime": "2026-12-20T10:00:00+09:00"},
                )],
                "nextSyncToken": "after-window",
            })
        return httpx.Response(500, json={"error": "should-not-write"})

    async with pool.acquire() as conn:
        await _writable(conn, sealer)
        await conn.execute(
            """INSERT INTO calendar_events(
                 id, account, calendar_id, event_id, status, summary, organizer_self,
                 start_at, end_at, all_day, source_kind, sync_state, uid)
               VALUES ($1, $2, 'primary', 'win_inst', 'confirmed', $3, true, $4, $5, false, 'gcal', 'pending_push', 'win-uid@example.test')""",
            rid, ACCOUNT, sealer.seal("窗口期改过"), start, start + timedelta(hours=1),
        )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        out = await gcal.sync(pool, sealer, http)
    assert isinstance(out[ACCOUNT], dict)
    assert [item for item in calls if item[0] != "GET"] == []
    async with pool.acquire() as conn:
        row = await conn.fetchrow("SELECT * FROM calendar_events WHERE id=$1", rid)
    assert row["gcal_recurring_event_id"] == "win-master"
    assert row["sync_state"] == "pending_push"
    assert sealer.open(row["summary"]) == "窗口期改过"


@pytest.mark.asyncio(loop_scope="session")
async def test_mail_rsvp_does_not_rewrite_google_recurring_but_still_sends(pool, clean, settings, monkeypatch):
    """同 uid 的接受/谢绝不改 Google 重复日程，回执照发。普通邮件邀请仍会落成自己的一条。"""
    sealer = _sealer(settings)
    shared = "series-uid@example.test"
    start = datetime(2026, 12, 20, 10, 0, tzinfo=JST)
    sent: list[str] = []

    class _Gmail:
        def __init__(self, *args, **kwargs):
            pass

        async def token(self):
            return "tok"

        async def send_raw(self, raw, thread_id):
            sent.append(raw)
            return {"id": "sent-1"}

    monkeypatch.setattr(mailbox, "Gmail", _Gmail)
    async with pool.acquire() as conn:
        await _writable(conn, sealer)
        for day, eid in (("2026-12-13", "mi_a"), ("2026-12-20", "mi_b"), ("2026-12-27", "mi_c")):
            payload = _event(eid, iCalUID=shared, recurringEventId="mi", originalStartTime={"dateTime": f"{day}T10:00:00+09:00"})
            payload["start"] = {"dateTime": f"{day}T10:00:00+09:00"}
            payload["end"] = {"dateTime": f"{day}T11:00:00+09:00"}
            await gcal._upsert(conn, sealer, ACCOUNT, "primary", gcal.parse_event(payload))
        before = {
            r["id"]: (r["status"], r["start_at"], r["summary"])
            for r in await conn.fetch("SELECT id, status, start_at, summary FROM calendar_events")
        }
        ics = "\r\n".join([
            "BEGIN:VCALENDAR", "VERSION:2.0", "METHOD:REQUEST", "BEGIN:VEVENT",
            f"UID:{shared}", "DTSTAMP:20261206T000000Z",
            "ORGANIZER;CN=Org:mailto:org@example.test",
            f"ATTENDEE;PARTSTAT=NEEDS-ACTION;RSVP=TRUE:mailto:{ACCOUNT}",
            "DTSTART;TZID=Asia/Tokyo:20261220T150000", "DTEND;TZID=Asia/Tokyo:20261220T160000",
            "SUMMARY:虚构邀请", "END:VEVENT", "END:VCALENDAR", "",
        ])
        await conn.execute(
            "INSERT INTO mail_messages(id, account, received_at, sealed_ics, sealed_body) VALUES ($1, $2, now(), $3, '')",
            "msg-rsvp-1", ACCOUNT, sealer.seal(ics),
        )
        out = await mailbox.respond_ics(None, conn, sealer, "msg-rsvp-1", "decline", account_email=ACCOUNT, send_reply=True)
        assert out["ok"] is True and out["replied"] is True
        assert out["calendar_updated"] is False
        assert RECURRING in out["calendar_note"]
        assert sent
        after = {
            r["id"]: (r["status"], r["start_at"], r["summary"])
            for r in await conn.fetch("SELECT id, status, start_at, summary FROM calendar_events")
        }
        assert after == before

        plain = "\r\n".join([
            "BEGIN:VCALENDAR", "VERSION:2.0", "METHOD:REQUEST", "BEGIN:VEVENT",
            "UID:plain-invite@example.test", "DTSTAMP:20261206T000000Z",
            "ORGANIZER:mailto:org@example.test",
            f"ATTENDEE:mailto:{ACCOUNT}",
            "DTSTART;TZID=Asia/Tokyo:20261223T100000", "DTEND;TZID=Asia/Tokyo:20261223T110000",
            "SUMMARY:普通邀请", "END:VEVENT", "END:VCALENDAR", "",
        ])
        await conn.execute(
            "INSERT INTO mail_messages(id, account, received_at, sealed_ics) VALUES ($1, $2, now(), $3)",
            "msg-rsvp-2", ACCOUNT, sealer.seal(plain),
        )
        sent.clear()
        plain_out = await mailbox.respond_ics(None, conn, sealer, "msg-rsvp-2", "accept", account_email=ACCOUNT, send_reply=True)
        assert plain_out["calendar_updated"] is True and plain_out["replied"] is True and sent
        stored = await conn.fetchrow("SELECT calendar_id, source_kind, status FROM calendar_events WHERE uid='plain-invite@example.test'")
        assert stored["calendar_id"] == "mail_ics" and stored["source_kind"] == "local" and stored["status"] == "confirmed"
        assert gcal.readonly_reason(await conn.fetchrow("SELECT * FROM calendar_events WHERE uid='plain-invite@example.test'"), sealer) == ""
    del start


def _app(settings, monkeypatch):
    _setup(monkeypatch)
    return server.build_app(settings.model_copy(update={"dev_owner": True}))


async def _series(conn, sealer: Sealer) -> list[str]:
    ids = []
    for i, day in enumerate(("2026-12-13", "2026-12-20", "2026-12-27")):
        eid = f"a{i + 1}"
        rid = f"local/hakoniwa/{eid}"
        start = datetime.fromisoformat(f"{day}T10:00:00+09:00")
        await conn.execute(
            """INSERT INTO calendar_events(
                 id, account, calendar_id, event_id, status, summary, organizer_self,
                 start_at, end_at, all_day, source_kind, sync_state, uid, series_id, series_rule, etag)
               VALUES ($1, 'local', 'hakoniwa', $2, 'confirmed', $3, true, $4, $5, false, 'local', 'synced', $2, 'batch-s', 'weekly', 'e')""",
            rid, eid, sealer.seal(eid), start, start + timedelta(hours=1),
        )
        ids.append(rid)
    return ids


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("method,slot", [("PATCH", 2), ("PATCH", 3), ("DELETE", 2), ("DELETE", 3)])
async def test_batch_write_rolls_back_when_a_later_row_becomes_readonly(pool, clean, settings, monkeypatch, method, slot):
    """检查通过后，批次里靠后的一条在同一事务里变成只读：整批 403，前面已经写过的也回到原样。"""
    sealer = _sealer(settings)
    async with pool.acquire() as conn:
        ids = await _series(conn, sealer)
    seen = {"n": 0}
    real_save = caldav.save_owner_event
    real_delete = caldav.delete_owner_event

    async def _flip(conn, rid: str) -> None:
        await conn.execute(
            """UPDATE calendar_events
               SET source_kind='gcal', account=$2, calendar_id='primary', organizer_self=true,
                   gcal_recurring_event_id='late', gcal_has_recurrence=true
               WHERE id=$1""",
            rid, ACCOUNT,
        )

    async def save(conn, sealer, **kwargs):
        seen["n"] += 1
        if seen["n"] == slot:
            await _flip(conn, kwargs["rid"])
        return await real_save(conn, sealer, **kwargs)

    async def delete(conn, sealer, **kwargs):
        seen["n"] += 1
        if seen["n"] == slot:
            await _flip(conn, kwargs["rid"])
        return await real_delete(conn, sealer, **kwargs)

    if method == "PATCH":
        monkeypatch.setattr(caldav, "save_owner_event", save)
    else:
        monkeypatch.setattr(caldav, "delete_owner_event", delete)

    app = _app(settings, monkeypatch)
    with TestClient(app, client=("127.0.0.1", 5000), raise_server_exceptions=False) as tc:
        origin = {**OWNER, "Origin": settings.origin}
        if method == "PATCH":
            res = tc.patch("/api/space/calendar/events", headers=origin, json={
                "id": ids[0], "scope": "all", "title": "整批改", "date": "2026-12-13", "start_time": "10:00", "end_time": "11:00",
            })
        else:
            res = tc.delete(f"/api/space/calendar/events?id={ids[0]}&scope=all", headers=origin)
    assert res.status_code == 403, res.text
    assert res.json()["error"] == "readonly_source"
    async with pool.acquire() as conn:
        rows = await conn.fetch("SELECT id, status, summary, source_kind, account FROM calendar_events ORDER BY id")
    assert len(rows) == 3
    for row in rows:
        assert row["status"] == "confirmed"
        assert row["source_kind"] == "local" and row["account"] == "local"
        assert sealer.open(row["summary"]) in {"a1", "a2", "a3"}


@pytest.mark.asyncio(loop_scope="session")
async def test_owned_single_in_batch_still_updates_and_deletes(pool, clean, settings, monkeypatch):
    """整批事务没有把本人的普通单次 Google 日程误伤成只读。"""
    _setup(monkeypatch)
    sealer = _sealer(settings)
    start = datetime(2026, 12, 22, 10, 0, tzinfo=JST)
    rid = f"{ACCOUNT}/primary/solo_20261222"
    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO calendar_events(
                 id, account, calendar_id, event_id, status, summary, organizer_self,
                 start_at, end_at, all_day, source_kind, sync_state, uid, etag)
               VALUES ($1, $2, 'primary', 'solo_20261222', 'confirmed', $3, true, $4, $5, false, 'gcal', 'synced', 'solo_20261222', 'e')""",
            rid, ACCOUNT, sealer.seal("单次"), start, start + timedelta(hours=1),
        )
    s = settings.model_copy(update={"dev_owner": True})
    with TestClient(server.build_app(s), client=("127.0.0.1", 5000)) as tc:
        origin = {**OWNER, "Origin": s.origin}
        changed = tc.patch("/api/space/calendar/events", headers=origin, json={
            "id": rid, "title": "单次改过", "date": "2026-12-22", "start_time": "10:00", "end_time": "11:00",
        })
        assert changed.status_code == 200
        removed = tc.delete(f"/api/space/calendar/events?id={rid}", headers=origin)
        assert removed.status_code == 200
    async with pool.acquire() as conn:
        row = await conn.fetchrow("SELECT status, summary FROM calendar_events WHERE id=$1", rid)
    assert row["status"] == "cancelled"
    assert sealer.open(row["summary"]) == "单次改过"


@pytest.mark.asyncio(loop_scope="session")
async def test_undo_and_restore_block_gcal_recurring_and_never_spawn_ghost_single(pool, clean, settings):
    """W10 R-B1-01/02/03：本地推到 Google 后变成重复日程的行，undo_local 和 restore_event（撤改/撤删）均直接拒绝，绝不建幽灵单次。"""
    sealer = _sealer(settings)
    start = datetime(2026, 12, 20, 10, 0, tzinfo=JST)
    end = start + timedelta(hours=1)
    rid = f"{ACCOUNT}/primary/pushed_rec_1"
    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO calendar_events(
                 id, account, calendar_id, event_id, status, summary, location, description,
                 organizer_self, start_at, end_at, all_day, source_kind, sync_state, uid,
                 gcal_recurring_event_id, gcal_original_start, gcal_has_recurrence)
               VALUES ($1, $2, 'primary', 'pushed_rec_1', 'confirmed', $3, $4, $5,
                       true, $6, $7, false, 'local', 'synced', 'pushed-rec-uid',
                       'master-1', '2026-12-20T10:00:00+09:00', false)""",
            rid, ACCOUNT, sealer.seal("组会"), sealer.seal(""), sealer.seal(""), start, end,
        )
        # R-B1-01: undo_local 拒绝，不改成 cancelled / pending_delete
        with pytest.raises(gcal.ScheduleWriteError, match="重复日程"):
            await gcal.undo_local(conn, sealer, {
                "id": rid, "uid": "pushed-rec-uid", "summary": "组会", "location": "", "description": "",
                "all_day": False, "start_at": start.isoformat(), "end_at": end.isoformat(),
            })
        row = await conn.fetchrow("SELECT status, sync_state FROM calendar_events WHERE id=$1", rid)
        assert row["status"] == "confirmed" and row["sync_state"] == "synced"

        # R-B1-02: restore_event 撤「改」抛 ScheduleWriteError（不是裸 CalDAVForbiddenError）
        snap = {
            "summary": "组会", "location": "", "description": "",
            "all_day": False, "start_at": start.isoformat(), "end_at": end.isoformat(),
        }
        with pytest.raises(gcal.ScheduleWriteError, match="重复日程"):
            await gcal.restore_event(conn, sealer, {"id": rid, "uid": "pushed-rec-uid", "before": snap, "after": snap})

        # R-B1-03: 历史脏行（local + cancelled + synced + 重复身份），撤「删」拒绝且不新建幽灵单次
        await conn.execute("UPDATE calendar_events SET status='cancelled', sync_state='synced' WHERE id=$1", rid)
        before_cnt = await conn.fetchval("SELECT count(*) FROM calendar_events")
        with pytest.raises(gcal.ScheduleWriteError, match="重复日程"):
            await gcal.restore_event(conn, sealer, {"id": rid, "uid": "pushed-rec-uid", "before": snap})
        after_cnt = await conn.fetchval("SELECT count(*) FROM calendar_events")
        assert after_cnt == before_cnt


@pytest.mark.asyncio(loop_scope="session")
async def test_other_organizer_pending_delete_never_pushes_delete(pool, clean, settings):
    """W10 R-B1-06：他人组织的单次 Google 邀请即便误挂 pending_delete，出站守卫也绝不发 DELETE，且保留挂起态。"""
    sealer = _sealer(settings)
    start = datetime(2026, 12, 21, 14, 0, tzinfo=JST)
    rid = f"{ACCOUNT}/primary/other_org_1"
    calls: list[tuple[str, str]] = []
    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO calendar_events(
                 id, account, calendar_id, event_id, status, summary, organizer_self,
                 start_at, end_at, all_day, source_kind, sync_state, uid)
               VALUES ($1, $2, 'primary', 'other_org_1', 'cancelled', $3, false,
                       $4, $5, false, 'gcal', 'pending_delete', 'other-org-uid')""",
            rid, ACCOUNT, sealer.seal("外部会议"), start, start + timedelta(hours=1),
        )
        row = await conn.fetchrow("SELECT * FROM calendar_events WHERE id=$1", rid)
        async with httpx.AsyncClient(transport=httpx.MockTransport(_google(calls))) as http:
            assert await gcal._push_row_to_google(conn, sealer, http, {}, ACCOUNT, row, "Asia/Tokyo") is False
        assert calls == []
        still = await conn.fetchrow("SELECT sync_state, status FROM calendar_events WHERE id=$1", rid)
        assert still["sync_state"] == "pending_delete" and still["status"] == "cancelled"
