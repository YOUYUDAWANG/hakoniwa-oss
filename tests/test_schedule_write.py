"""虹夏把一件事写进他的日程：新增、排队推外部、他能撤销、没写权限也能先留下；从 Google 同步来的不能改（改删见 test_schedule_change.py）。"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
import pytest

from types import SimpleNamespace

from fakes import FakeNenrin
from hakoniwa import card_actions as actions, confirm_cards as items, desk_pack, gcal, nijika_mcp
from hakoniwa.auth import Principal
from hakoniwa.confirm_cards import ItemError
from hakoniwa.seal import Sealer

TOKYO = ZoneInfo("Asia/Tokyo")
OWNER = Principal("owner", "test", frozenset({"read", "write", "sealed"}), via="dev")
DAY = date(2026, 11, 13)


def _sealer(settings) -> Sealer:
    return Sealer(settings.seal_key.get_secret_value())


def _env(sealer: Sealer) -> actions.Env:
    return actions.Env(sealer=sealer, nenrin=FakeNenrin(), loop=None, today=DAY)


def _st(pool, env, settings):
    return SimpleNamespace(pool=pool, sealer=env.sealer, settings=settings, brain=SimpleNamespace(env=lambda: env, today_fn=lambda: env.today))


async def _cal_read(pool, sealer, days: int = 3, start_day: str = "2026-11-13") -> dict:
    async with pool.acquire() as c:
        evs = await gcal.agenda(c, sealer, date.fromisoformat(start_day), days, "Asia/Tokyo")
        cov = await gcal.coverage(c)
    note = "" if cov["connected"] else "还没连外部日历，空列表不代表没有安排"
    return {"events": evs, "coverage": cov, "note": note}


async def _local_count(pool) -> int:
    async with pool.acquire() as c:
        return await c.fetchval("SELECT count(*) FROM calendar_events WHERE account=$1", gcal.LOCAL_ACCOUNT)


@pytest.mark.asyncio(loop_scope="session")
async def test_she_writes_a_dated_event_and_he_can_undo_it(pool, clean, settings):
    """写成一条（有标题、日期，时间可有可无），他沿用管家那条撤销；日历没接上也不失败，空列表的说明保持原样。"""
    sealer = _sealer(settings)
    env = _env(sealer)
    st = _st(pool, env, settings)
    rec = await nijika_mcp._mcp_record(
        st, key="schedule:mentor:1114", kind="待办", title="周四和导师对稿", said=True,
        action={"type": "schedule_add", "title": "和导师对稿", "date": "2026-11-14", "time": "15:30", "end": "16:30",
                "location": "研究室", "note": "带上稿子"})
    assert rec["ok"] is True and "撤销" in rec["note"] and rec["result"].startswith("日程写上了：2026-11-14 15:30")
    allday = await nijika_mcp._mcp_record(
        st, key="schedule:draft:1115", kind="待办", title="周五交稿", said=True,
        action={"type": "schedule_add", "title": "交稿", "date": "2026-11-15"})
    assert allday["ok"] is True and "全天" in allday["result"]

    async with pool.acquire() as c:
        cover = await gcal.coverage(c)
        assert cover["connected"] is False and cover["last_sync"] is None
        timed = await gcal.agenda(c, sealer, date(2026, 11, 14), 1, "Asia/Tokyo")
        one = next(e for e in timed if e["summary"] == "和导师对稿")
        assert one["local"] is True and one["all_day"] is False and one["location"] == "研究室" and one["description"] == "带上稿子"
        assert one["start_at"].startswith("2026-11-14T15:30:00") and one["end_at"].startswith("2026-11-14T16:30:00")
        assert one["attendees"] == [] and one["organizer_self"] is True and not one["link"]
        assert one["id"].startswith(f"{gcal.LOCAL_ACCOUNT}/{gcal.LOCAL_CALENDAR}/")
        queued = await c.fetchrow(
            "SELECT sync_state, uid FROM calendar_events WHERE id=$1", one["id"])
        assert queued["sync_state"] == "pending_push"
        assert str(queued["uid"]).startswith("hk-") and str(queued["uid"]).endswith("@hakoniwa")
        day = await gcal.agenda(c, sealer, date(2026, 11, 15), 1, "Asia/Tokyo")
        whole = next(e for e in day if e["summary"] == "交稿")
        assert whole["all_day"] is True and whole["local"] is True
        assert all(e["summary"] != "交稿" for e in await gcal.agenda(c, sealer, date(2026, 11, 16), 1, "Asia/Tokyo"))
        stored = await items.get(c, sealer, rec["item"], env.today)
    assert stored["can_undo"] is True and stored["status"] == "done"

    pack = await desk_pack.build(pool, sealer, now_dt=datetime(2026, 11, 13, 1, 0, tzinfo=UTC), today_d=DAY)
    shown = {e["summary"]: e for e in pack["calendar"]["events"]}
    assert shown["和导师对稿"]["local"] is True and shown["和导师对稿"]["note"] == "带上稿子" and shown["和导师对稿"]["location"] == "研究室"
    assert "交稿" in shown and "不代表他没有安排" in pack["calendar"]["note"]
    looked = await _cal_read(pool, sealer, days=3, start_day="2026-11-13")
    assert any(e["summary"] == "和导师对稿" for e in looked["events"])
    assert looked["coverage"]["connected"] is False and "不代表没有安排" in looked["note"]

    soon = datetime.now(TOKYO) + timedelta(minutes=20)
    near = await nijika_mcp._mcp_record(
        st, key="schedule:soon", kind="待办", title="快开始的一件", said=True,
        action={"type": "schedule_add", "title": "快开始的一件", "date": soon.date().isoformat(), "time": soon.strftime("%H:%M")})
    assert near["ok"] is True
    async with pool.acquire() as c:
        assert await gcal.remind(c, sealer) == 1
        assert await gcal.remind(c, sealer) == 0
        await c.execute(
            """INSERT INTO calendar_events(id, account, calendar_id, event_id, status, summary, location, start_at, end_at, all_day)
               VALUES ('me@example.com/primary/soon', 'me@example.com', 'primary', 'soon', 'confirmed', $1, '', $2, $3, false)""",
            sealer.seal("外部组会"), soon, soon + timedelta(hours=1))
        assert await gcal.remind(c, sealer) == 1
        titles = [sealer.open(row["title"]) for row in await c.fetch("SELECT title FROM events WHERE source='gcal' AND kind='starting'")]
        assert len(titles) == 2 and any("外部组会" in t for t in titles) and any("快开始的一件" in t for t in titles)

    async with pool.acquire() as c:
        undone = await items.undo(c, env, rec["item"], OWNER)
        assert undone["status"] == "undone" and "撤掉了" in undone["result"]
        await items.undo(c, env, allday["item"], OWNER)
        await items.undo(c, env, near["item"], OWNER)
        left = await gcal.agenda(c, sealer, date(2026, 11, 14), 3, "Asia/Tokyo")
        assert all(e["summary"] not in ("和导师对稿", "交稿", "快开始的一件") for e in left)
        assert await c.fetchval("SELECT count(*) FROM calendar_events WHERE account=$1", gcal.LOCAL_ACCOUNT) == 0
        with pytest.raises(ItemError):
            await items.undo(c, env, rec["item"], OWNER)
        cover = await gcal.coverage(c)
    again = await _cal_read(pool, sealer, days=1, start_day="2026-11-14")
    assert again["coverage"]["connected"] is False and "不代表没有安排" in again["note"] and cover["connected"] is False


@pytest.mark.asyncio(loop_scope="session")
async def test_write_does_not_need_an_external_calendar(pool, clean, settings):
    """一个邮箱都没连、同步表是空的，她照样能写上，而且不能把空同步说成他今天没有安排。"""
    sealer = _sealer(settings)
    env = _env(sealer)
    st = _st(pool, env, settings)
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT count(*) FROM mail_accounts") == 0
        assert await c.fetchval("SELECT count(*) FROM calendar_sync") == 0
        assert (await gcal.coverage(c))["connected"] is False
    rec = await nijika_mcp._mcp_record(
        st, key="schedule:offline", kind="待办", title="没接日历也要记上", said=True,
        action={"type": "schedule_add", "title": "去图书馆", "date": "2026-11-13", "time": "9:00"})
    assert rec["ok"] is True
    async with pool.acquire() as c:
        got = await gcal.agenda(c, sealer, DAY, 1, "Asia/Tokyo")
    assert [e["summary"] for e in got] == ["去图书馆"] and got[0]["start_at"].startswith("2026-11-13T09:00:00")
    looked = await _cal_read(pool, sealer, days=1, start_day="2026-11-13")
    assert looked["events"] and looked["coverage"]["connected"] is False and "不代表没有安排" in looked["note"]


@pytest.mark.asyncio(loop_scope="session")
async def test_she_cannot_change_an_event_already_on_his_schedule(pool, clean, settings):
    """从 Google 同步来的日程她改不了、删不了（和日历页一样）。她刚提议、他还没确认的，还不会落进日程。"""
    sealer = _sealer(settings)
    env = _env(sealer)
    gid = "me@example.com/primary/existing"
    start = datetime(2026, 11, 14, 10, 0, tzinfo=TOKYO)
    async with pool.acquire() as c:
        await c.execute(
            """INSERT INTO calendar_events(id, account, calendar_id, event_id, status, summary, location, description, start_at, end_at, all_day, organizer_self)
               VALUES ($1, 'me@example.com', 'primary', 'existing', 'confirmed', $2, '', '', $3, $4, false, false)""",
            gid, sealer.seal("组会"), start, start + timedelta(hours=1))
        before = dict(await c.fetchrow("SELECT * FROM calendar_events WHERE id=$1", gid))

    # 计划阶段 4.2 起改删走 schedule_update / schedule_delete；从 Google 同步来的（这一件）照旧改不了，见 test_schedule_change.py
    with pytest.raises(actions.ActionError, match="不走集合增改"):
        actions.parse({"type": "update", "collection": "calendar_events", "id": 1, "data": {"summary": "改掉"}})
    with pytest.raises(actions.ActionError, match="schedule_update"):
        actions.parse({"type": "schedule_add", "title": "改掉组会", "date": "2026-11-14", "id": gid})
    # Wave B 解绑：忽略多余 remind 字段而非报错
    assert actions.parse({"type": "schedule_add", "title": "会", "date": "2026-11-14", "time": "15:00", "remind": "30分钟"})["title"] == "会"
    with pytest.raises(actions.ActionError, match="YYYY-MM-DD"):
        actions.parse({"type": "schedule_add", "title": "会", "date": "11月14日"})

    async with pool.acquire() as c:
        with pytest.raises(actions.ActionError, match="他人组织的谷歌日历邀请"):
            await actions.execute(c, env, {"type": "schedule_delete", "id": gid}, actions.BUTLER, ref="nope", said=True)
        with pytest.raises(actions.ActionError, match="不是写进他日程"):
            await actions.undo(c, env, {"type": "remove_schedule", "id": gid, "summary": "组会", "all_day": False,
                                        "start_at": start.isoformat(), "end_at": None, "location": "", "description": ""})
        after = dict(await c.fetchrow("SELECT * FROM calendar_events WHERE id=$1", gid))
    assert before == after

    # Wave B 解绑：可撤销本地日程不再因 said=False 拒绝直接写入
    st = _st(pool, env, settings)
    allowed_bg = await nijika_mcp._mcp_record(
        st, key="schedule:bg", kind="待办", title="后台也可直接写可撤销日程", said=False,
        action={"type": "schedule_add", "title": "后台写的", "date": "2026-11-14", "time": "18:00"})
    assert allowed_bg["ok"] is True
    assert await _local_count(pool) == 1

    pending = await nijika_mcp._mcp_suggest(
        st, key="schedule:pending", kind="待办", title="把对稿记上日程",
        did="日程里还没有这件",
        action={"type": "schedule_add", "title": "和导师对稿", "date": "2026-11-14", "time": "15:30"},
        options=[{"label": "记上日程", "does": "accept"}])
    assert pending["ok"] is True and await _local_count(pool) == 1
    async with pool.acquire() as c:
        assert dict(await c.fetchrow("SELECT * FROM calendar_events WHERE id=$1", gid)) == before
        decided = await items.decide(c, env, pending["item"], "accept", OWNER)
    assert decided["status"] == "accepted" and decided["can_undo"] is True and await _local_count(pool) == 2
    async with pool.acquire() as c:
        assert dict(await c.fetchrow("SELECT * FROM calendar_events WHERE id=$1", gid)) == before
        hers = await c.fetch("SELECT id, summary FROM calendar_events WHERE account=$1 ORDER BY id", gcal.LOCAL_ACCOUNT)
        assert {sealer.open(r["summary"]) for r in hers} == {"后台写的", "和导师对稿"}
        with pytest.raises(actions.ActionError, match="schedule_update"):
            actions.parse({"type": "schedule_add", "title": "改她刚写的", "date": "2026-11-14", "id": hers[-1]["id"]})
        undone = await items.undo(c, env, pending["item"], OWNER)
        assert undone["status"] == "undone"
        undone_bg = await items.undo(c, env, allowed_bg["item"], OWNER)
        assert undone_bg["status"] == "undone"
        assert await c.fetchval("SELECT count(*) FROM calendar_events WHERE account=$1", gcal.LOCAL_ACCOUNT) == 0
        assert dict(await c.fetchrow("SELECT * FROM calendar_events WHERE id=$1", gid)) == before


@pytest.mark.asyncio(loop_scope="session")
async def test_schedule_write_rolls_back_with_the_undo_record(pool, clean, settings, monkeypatch):
    """日程行和可撤销记录在同一个事务里。撤销记录写不进去时，日程也不留。"""
    sealer = _sealer(settings)
    env = _env(sealer)
    st = _st(pool, env, settings)

    async def boom(*_a, **_k):
        raise RuntimeError("撤销记录写不进去")

    monkeypatch.setattr(items, "create", boom)
    with pytest.raises(RuntimeError, match="撤销记录写不进去"):
        await nijika_mcp._mcp_record(
            st, key="schedule:atomic", kind="待办", title="这条不该留下", said=True,
            action={"type": "schedule_add", "title": "不该留下", "date": "2026-11-14", "time": "12:00"})
    assert await _local_count(pool) == 0
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT count(*) FROM butler_items") == 0

    async with pool.acquire() as c:
        with pytest.raises(RuntimeError, match="中途失败"):
            async with c.transaction():
                await actions.execute(c, env, actions.parse(
                    {"type": "schedule_add", "title": "也会回去", "date": "2026-11-14"}), actions.BUTLER, ref="roll", said=True)
                raise RuntimeError("中途失败")
        assert await c.fetchval("SELECT count(*) FROM calendar_events WHERE account=$1", gcal.LOCAL_ACCOUNT) == 0


@pytest.mark.asyncio(loop_scope="session")
async def test_midnight_without_end_is_visible_only_on_its_day(pool, clean, settings):
    sealer = _sealer(settings)
    async with pool.acquire() as c:
        await gcal.write_local(c, sealer, {"title": "零点出发", "date": "2026-11-14", "time": "00:00"})
        await gcal.write_local(c, sealer, {"title": "前一天全天", "date": "2026-11-13"})
        assert [e["summary"] for e in await gcal.agenda(c, sealer, date(2026, 11, 14))] == ["零点出发"]
        assert not await gcal.agenda(c, sealer, date(2026, 11, 15))


@pytest.mark.asyncio(loop_scope="session")
async def test_undo_after_google_remap_queues_remote_delete(pool, clean, settings):
    """推到 Google 后主键会改成邮箱/primary/…；撤销仍按 uid 找回，并排队远端删除。"""
    sealer = _sealer(settings)
    async with pool.acquire() as c:
        note, undo, _ = await gcal.write_local(
            c, sealer, {"title": "推出去再撤", "date": "2026-11-20", "time": "10:00", "note": "私密"})
        assert "推出去再撤" in note and undo["uid"].endswith("@hakoniwa")
        old_id = undo["id"]
        new_id = "owner@example.com/primary/gcal-remapped-1"
        await c.execute(
            """UPDATE calendar_events
               SET id=$2, account='owner@example.com', calendar_id='primary', event_id='gcal-remapped-1',
                   sync_state='synced', html_link='https://calendar.google.com/event?eid=1'
               WHERE id=$1""",
            old_id, new_id,
        )
        msg = await gcal.undo_local(c, sealer, undo)
        assert "撤掉了" in msg
        row = await c.fetchrow("SELECT status, sync_state, account FROM calendar_events WHERE id=$1", new_id)
        assert row["status"] == "cancelled" and row["sync_state"] == "pending_delete"
        assert row["account"] == "owner@example.com"
        assert await c.fetchval("SELECT count(*) FROM calendar_events WHERE id=$1", old_id) == 0


@pytest.mark.asyncio(loop_scope="session")
async def test_undo_during_inflight_create_keeps_cancel_when_response_is_lost(pool, clean, settings):
    """创建请求已发出、远端已成功、响应还没回来时撤销，随后响应丢失。

    本地保持撤销。远端即使用另一个 id、换过 iCalUID 被拉回来，也不显示；知道真实 id 后删掉它。
    """
    sealer = _sealer(settings)
    title = "途中撤销的对稿"
    posted = asyncio.Event()
    release = asyncio.Event()
    remote: dict[str, dict] = {}
    deleted: list[str] = []
    sent: list[dict] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "POST" and path == "/calendar/v3/calendars/primary/events":
            body = json.loads(request.content.decode())
            sent.append(body)
            remote["orphan-remote-1"] = {
                "id": "orphan-remote-1",
                "status": "confirmed",
                "summary": body.get("summary") or "",
                "location": body.get("location") or "",
                "description": body.get("description") or "",
                "start": body["start"],
                "end": body["end"],
                # 远端编号是对方生成的，iCalUID 也被换过。扩展属性还在，靠它认回。
                "iCalUID": "user@example.com",
                "extendedProperties": body.get("extendedProperties") or {},
                "htmlLink": "https://calendar.google.com/event?eid=orphan",
                "updated": "2026-11-14T01:02:03Z",
                "organizer": {"self": True, "email": "me@example.com"},
            }
            posted.set()
            await release.wait()
            raise httpx.ReadError("创建响应丢失")
        if request.method == "GET" and path == "/calendar/v3/calendars/primary/events":
            if posted.is_set() and request.url.params.get("privateExtendedProperty"):
                return httpx.Response(503, json={"error": {"message": "lookup unavailable"}})
            return httpx.Response(200, json={"items": list(remote.values()), "nextSyncToken": "tok-after-lost-create"})
        if request.method == "DELETE" and path.startswith("/calendar/v3/calendars/primary/events/"):
            eid = path.rsplit("/", 1)[-1]
            if eid not in remote:
                return httpx.Response(404, json={"error": {"message": "not found"}})
            remote.pop(eid, None)
            deleted.append(eid)
            return httpx.Response(204)
        return httpx.Response(404, json={"error": {"message": "no such call"}})

    async with pool.acquire() as push_conn:
        _note, undo, _meta = await gcal.write_local(
            push_conn, sealer, {"title": title, "date": "2026-11-20", "time": "15:00", "note": "带稿"},
        )
        rid = undo["id"]
        uid = undo["uid"]

        async def push() -> bool:
            row = await push_conn.fetchrow("SELECT * FROM calendar_events WHERE id=$1", rid)
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
                return await gcal._push_row_to_google(
                    push_conn, sealer, http, {}, "me@example.com", row, "Asia/Tokyo",
                )

        task = asyncio.create_task(push())
        await asyncio.wait_for(posted.wait(), timeout=5)
        async with pool.acquire() as undo_conn:
            inflight = await undo_conn.fetchrow("SELECT sync_state, status FROM calendar_events WHERE id=$1", rid)
            assert inflight["sync_state"] == "pushing" and inflight["status"] == "confirmed"
            assert remote and sent
            assert "id" not in sent[0] and sent[0].get("iCalUID") == uid
            assert (sent[0].get("extendedProperties") or {}).get("private", {}).get("hakoniwaUid") == uid
            msg = await gcal.undo_local(undo_conn, sealer, undo)
            held = await undo_conn.fetchrow("SELECT status, sync_state, uid FROM calendar_events WHERE id=$1", rid)
        assert "撤掉了" in msg
        assert held["status"] == "cancelled" and held["sync_state"] == "pending_delete" and held["uid"] == uid
        release.set()
        assert (await task) is False

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            left = await gcal.agenda(push_conn, sealer, date(2026, 11, 20), 1, "Asia/Tokyo")
            assert all(e["summary"] != title for e in left)
            assert await push_conn.fetchval("SELECT count(*) FROM calendar_events WHERE status <> 'cancelled'") == 0
            # 响应已经丢了，远端那条还在。拉回来也不能重新显示。
            assert "orphan-remote-1" in remote
            await gcal.sync_calendar(
                push_conn, sealer, http, {}, "me@example.com",
                {"id": "primary", "summary": "主日历"}, bootstrap=True,
            )
            pulled = await gcal.agenda(push_conn, sealer, date(2026, 11, 20), 3, "Asia/Tokyo")
            assert all(e["summary"] != title for e in pulled)
            assert await push_conn.fetchval("SELECT count(*) FROM calendar_events WHERE status <> 'cancelled'") == 0
            adopted = await push_conn.fetchrow(
                """SELECT id, status, sync_state, event_id, account
                   FROM calendar_events WHERE event_id='orphan-remote-1'""",
            )
            assert adopted is not None
            assert adopted["status"] == "cancelled" and adopted["sync_state"] == "pending_delete"
            assert adopted["id"] == "me@example.com/primary/orphan-remote-1"
            assert adopted["account"] == "me@example.com"
            row = await push_conn.fetchrow("SELECT * FROM calendar_events WHERE id=$1", adopted["id"])
            assert await gcal._push_row_to_google(
                push_conn, sealer, http, {}, "me@example.com", row, "Asia/Tokyo",
            ) is True
        assert deleted == ["orphan-remote-1"]
        assert "orphan-remote-1" not in remote
        async with pool.acquire() as check:
            again = await gcal.agenda(check, sealer, date(2026, 11, 20), 3, "Asia/Tokyo")
            assert all(e["summary"] != title for e in again)
            assert await check.fetchval("SELECT count(*) FROM calendar_events WHERE status <> 'cancelled'") == 0
            final = await check.fetchrow(
                "SELECT status, sync_state FROM calendar_events WHERE event_id='orphan-remote-1'",
            )
            assert final["status"] == "cancelled" and final["sync_state"] == "synced"


@pytest.mark.asyncio(loop_scope="session")
async def test_stale_pull_after_uid_delete_does_not_resurrect_cancelled_create(pool, clean, settings):
    """同步已经拿到远端 confirmed 事件、还没写入本地时，撤销清理按 uid 把远端删掉。

    删除成功后取消痕迹标成 synced，主键仍是原来的本地 id。随后那份旧结果才进入拉取，
    不能把已撤掉的日程重新显示；痕迹保持已完成，不重新排队。
    """
    sealer = _sealer(settings)
    title = "删掉之后才落地的对稿"
    posted = asyncio.Event()
    release = asyncio.Event()
    remote: dict[str, dict] = {}
    snapshot: list[dict] = []
    deleted: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "POST" and path == "/calendar/v3/calendars/primary/events":
            body = json.loads(request.content.decode())
            event = {
                "id": "stale-remote-9",
                "status": "confirmed",
                "summary": body.get("summary") or "",
                "location": body.get("location") or "",
                "description": body.get("description") or "",
                "start": body["start"],
                "end": body["end"],
                # 创建不带资源编号。远端 iCalUID 可能是我们的 uid，也可能被换成别的；清理按扩展属性找到并删掉。
                "iCalUID": body.get("iCalUID") or "user@example.com",
                "extendedProperties": body.get("extendedProperties") or {},
                "htmlLink": "https://calendar.google.com/event?eid=stale",
                "updated": "2026-11-14T01:02:03Z",
                "organizer": {"self": True, "email": "me@example.com"},
            }
            remote["stale-remote-9"] = event
            snapshot.append(json.loads(json.dumps(event)))
            posted.set()
            await release.wait()
            raise httpx.ReadError("创建响应丢失")
        if request.method == "GET" and path == "/calendar/v3/calendars/primary/events":
            if request.url.params.get("privateExtendedProperty"):
                want = request.url.params.get("privateExtendedProperty").split("=", 1)[1]
                items = [e for e in remote.values()
                         if (e.get("extendedProperties") or {}).get("private", {}).get("hakoniwaUid") == want and e.get("status") != "cancelled"]
                return httpx.Response(200, json={"items": items})
            # 列表返回删除前就拿到的那份 confirmed。远端其实已经没了。
            return httpx.Response(200, json={"items": list(snapshot), "nextSyncToken": "tok-stale-after-delete"})
        if request.method == "DELETE" and path.startswith("/calendar/v3/calendars/primary/events/"):
            eid = path.rsplit("/", 1)[-1]
            if eid not in remote:
                return httpx.Response(404, json={"error": {"message": "not found"}})
            remote.pop(eid, None)
            deleted.append(eid)
            return httpx.Response(204)
        return httpx.Response(404, json={"error": {"message": "no such call"}})

    async with pool.acquire() as push_conn:
        _note, undo, _meta = await gcal.write_local(
            push_conn, sealer, {"title": title, "date": "2026-11-21", "time": "11:00", "note": "旧结果"},
        )
        rid = undo["id"]
        uid = undo["uid"]

        async def push() -> bool:
            row = await push_conn.fetchrow("SELECT * FROM calendar_events WHERE id=$1", rid)
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
                return await gcal._push_row_to_google(
                    push_conn, sealer, http, {}, "me@example.com", row, "Asia/Tokyo",
                )

        task = asyncio.create_task(push())
        await asyncio.wait_for(posted.wait(), timeout=5)
        async with pool.acquire() as undo_conn:
            msg = await gcal.undo_local(undo_conn, sealer, undo)
        assert "撤掉了" in msg
        release.set()
        assert (await task) is False

        trace = await push_conn.fetchrow(
            "SELECT id, status, sync_state, account, uid FROM calendar_events WHERE id=$1", rid,
        )
        assert trace["status"] == "cancelled" and trace["sync_state"] == "synced"
        assert trace["id"] == rid and trace["account"] == gcal.LOCAL_ACCOUNT and trace["uid"] == uid
        assert deleted == ["stale-remote-9"]
        assert "stale-remote-9" not in remote
        assert snapshot and snapshot[0]["status"] == "confirmed"
        assert await push_conn.fetchval("SELECT count(*) FROM calendar_events WHERE status <> 'cancelled'") == 0
        remote_rid = "me@example.com/primary/stale-remote-9"
        assert await push_conn.fetchval("SELECT count(*) FROM calendar_events WHERE id=$1", remote_rid) == 0

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            await gcal.sync_calendar(
                push_conn, sealer, http, {}, "me@example.com",
                {"id": "primary", "summary": "主日历"}, bootstrap=True,
            )
            shown = await gcal.agenda(push_conn, sealer, date(2026, 11, 21), 1, "Asia/Tokyo")
            assert all(e["summary"] != title for e in shown)
            assert await push_conn.fetchval("SELECT count(*) FROM calendar_events WHERE status <> 'cancelled'") == 0
            kept = await push_conn.fetchrow(
                "SELECT id, status, sync_state, account FROM calendar_events WHERE uid=$1", uid,
            )
            assert kept["id"] == rid and kept["account"] == gcal.LOCAL_ACCOUNT
            assert kept["status"] == "cancelled" and kept["sync_state"] == "synced"
            assert await push_conn.fetchval("SELECT count(*) FROM calendar_events WHERE id=$1", remote_rid) == 0

            # 旧结果若已经落成确认日程，下一次同一份拉取也要清掉，不能继续显示。
            span = await push_conn.fetchrow("SELECT start_at, end_at FROM calendar_events WHERE id=$1", rid)
            await push_conn.execute(
                """INSERT INTO calendar_events(
                     id, account, calendar_id, event_id, status, summary, start_at, end_at, all_day,
                     uid, source_kind, sync_state
                   )
                   VALUES ($1, 'me@example.com', 'primary', 'stale-remote-9', 'confirmed', $2, $3, $4, false, $5, 'gcal', 'synced')""",
                remote_rid, sealer.seal(title), span["start_at"], span["end_at"], uid,
            )
            assert any(e["summary"] == title for e in await gcal.agenda(push_conn, sealer, date(2026, 11, 21), 1, "Asia/Tokyo"))
            await gcal.sync_calendar(
                push_conn, sealer, http, {}, "me@example.com",
                {"id": "primary", "summary": "主日历"}, bootstrap=False,
            )
        again = await gcal.agenda(push_conn, sealer, date(2026, 11, 21), 1, "Asia/Tokyo")
        assert all(e["summary"] != title for e in again)
        assert await push_conn.fetchval("SELECT count(*) FROM calendar_events WHERE status <> 'cancelled'") == 0
        assert await push_conn.fetchval("SELECT count(*) FROM calendar_events WHERE id=$1", remote_rid) == 0
        final = await push_conn.fetchrow(
            "SELECT id, status, sync_state FROM calendar_events WHERE uid=$1", uid,
        )
        assert final["id"] == rid and final["status"] == "cancelled" and final["sync_state"] == "synced"


@pytest.mark.asyncio(loop_scope="session")
async def test_stale_pull_after_remapped_delete_does_not_resurrect_cancelled_create(pool, clean, settings):
    """创建响应丢失后，首次拉取把取消痕迹改到远端主键，删除成功再标成 synced。

    删除前取得的 confirmed 结果若在这之后落地，不能把日程重新显示。
    痕迹留在远端主键上，保持已取消、已同步，不重新排队。
    """
    sealer = _sealer(settings)
    title = "映射之后才落地的对稿"
    posted = asyncio.Event()
    release = asyncio.Event()
    remote: dict[str, dict] = {}
    snapshot: list[dict] = []
    deleted: list[str] = []
    serve_stale = False

    async def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "POST" and path == "/calendar/v3/calendars/primary/events":
            body = json.loads(request.content.decode())
            event = {
                "id": "remap-remote-4",
                "status": "confirmed",
                "summary": body.get("summary") or "",
                "location": body.get("location") or "",
                "description": body.get("description") or "",
                "start": body["start"],
                "end": body["end"],
                # 远端编号是对方生成的，iCalUID 也被换过。扩展属性还在，第一次拉取才能对上并改写主键。
                "iCalUID": "user@example.com",
                "extendedProperties": body.get("extendedProperties") or {},
                "htmlLink": "https://calendar.google.com/event?eid=remap",
                "updated": "2026-11-14T01:02:03Z",
                "organizer": {"self": True, "email": "me@example.com"},
            }
            remote["remap-remote-4"] = event
            snapshot.append(json.loads(json.dumps(event)))
            posted.set()
            await release.wait()
            raise httpx.ReadError("创建响应丢失")
        if request.method == "GET" and path == "/calendar/v3/calendars/primary/events":
            if posted.is_set() and request.url.params.get("privateExtendedProperty"):
                return httpx.Response(503, json={"error": {"message": "lookup unavailable"}})
            # 删除完成后，列表仍交还删除前就拿到的那份 confirmed。远端其实已经没了。
            items = list(snapshot) if serve_stale else list(remote.values())
            return httpx.Response(200, json={"items": items, "nextSyncToken": "tok-stale-after-remap"})
        if request.method == "DELETE" and path.startswith("/calendar/v3/calendars/primary/events/"):
            eid = path.rsplit("/", 1)[-1]
            if eid not in remote:
                return httpx.Response(404, json={"error": {"message": "not found"}})
            remote.pop(eid, None)
            deleted.append(eid)
            return httpx.Response(204)
        return httpx.Response(404, json={"error": {"message": "no such call"}})

    async with pool.acquire() as push_conn:
        _note, undo, _meta = await gcal.write_local(
            push_conn, sealer, {"title": title, "date": "2026-11-22", "time": "16:00", "note": "旧结果"},
        )
        rid = undo["id"]
        uid = undo["uid"]

        async def push() -> bool:
            row = await push_conn.fetchrow("SELECT * FROM calendar_events WHERE id=$1", rid)
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
                return await gcal._push_row_to_google(
                    push_conn, sealer, http, {}, "me@example.com", row, "Asia/Tokyo",
                )

        task = asyncio.create_task(push())
        await asyncio.wait_for(posted.wait(), timeout=5)
        async with pool.acquire() as undo_conn:
            msg = await gcal.undo_local(undo_conn, sealer, undo)
        assert "撤掉了" in msg
        release.set()
        assert (await task) is False

        held = await push_conn.fetchrow(
            "SELECT id, status, sync_state, account, uid FROM calendar_events WHERE id=$1", rid,
        )
        assert held["status"] == "cancelled" and held["sync_state"] == "pending_delete"
        assert held["id"] == rid and held["account"] == gcal.LOCAL_ACCOUNT and held["uid"] == uid
        assert deleted == []
        assert "remap-remote-4" in remote
        assert snapshot and snapshot[0]["status"] == "confirmed"
        remote_rid = "me@example.com/primary/remap-remote-4"

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            await gcal.sync_calendar(
                push_conn, sealer, http, {}, "me@example.com",
                {"id": "primary", "summary": "主日历"}, bootstrap=True,
            )
            adopted = await push_conn.fetchrow(
                """SELECT id, status, sync_state, account, event_id, source_kind, uid
                   FROM calendar_events WHERE event_id='remap-remote-4'""",
            )
            assert adopted is not None
            assert adopted["id"] == remote_rid and adopted["account"] == "me@example.com"
            assert adopted["status"] == "cancelled" and adopted["sync_state"] == "pending_delete"
            assert adopted["source_kind"] == "local" and adopted["uid"] == uid
            assert await push_conn.fetchval("SELECT count(*) FROM calendar_events WHERE id=$1", rid) == 0
            assert all(
                e["summary"] != title
                for e in await gcal.agenda(push_conn, sealer, date(2026, 11, 22), 1, "Asia/Tokyo")
            )
            row = await push_conn.fetchrow("SELECT * FROM calendar_events WHERE id=$1", remote_rid)
            assert await gcal._push_row_to_google(
                push_conn, sealer, http, {}, "me@example.com", row, "Asia/Tokyo",
            ) is True
            assert deleted == ["remap-remote-4"]
            assert "remap-remote-4" not in remote
            settled = await push_conn.fetchrow(
                "SELECT id, status, sync_state, source_kind FROM calendar_events WHERE id=$1", remote_rid,
            )
            assert settled["status"] == "cancelled" and settled["sync_state"] == "synced"
            assert settled["source_kind"] == "local"
            assert await push_conn.fetchval("SELECT count(*) FROM calendar_events WHERE status <> 'cancelled'") == 0

            serve_stale = True
            await gcal.sync_calendar(
                push_conn, sealer, http, {}, "me@example.com",
                {"id": "primary", "summary": "主日历"}, bootstrap=False,
            )

        again = await gcal.agenda(push_conn, sealer, date(2026, 11, 22), 1, "Asia/Tokyo")
        assert all(e["summary"] != title for e in again)
        assert await push_conn.fetchval("SELECT count(*) FROM calendar_events WHERE status <> 'cancelled'") == 0
        assert await push_conn.fetchval(
            "SELECT count(*) FROM calendar_events WHERE event_id='remap-remote-4'",
        ) == 1
        final = await push_conn.fetchrow(
            "SELECT id, status, sync_state, account, source_kind FROM calendar_events WHERE uid=$1", uid,
        )
        assert final["id"] == remote_rid and final["account"] == "me@example.com"
        assert final["status"] == "cancelled" and final["sync_state"] == "synced"
        assert final["source_kind"] == "local"


@pytest.mark.asyncio(loop_scope="session")
async def test_pull_paused_after_cancel_check_does_not_insert_after_undo_and_delete(
    pool, clean, settings, monkeypatch,
):
    """远端创建成功后，拉取先查取消痕迹得到「还没撤销」并停在插入前；
    随后撤销落地、创建响应丢失、远端按编号删掉并标成 synced，拉取再继续往下写：
    本地不能重新出现已确认日程，远端那条也不能再被拉回来显示。
    """
    sealer = _sealer(settings)
    title = "查完取消后才撤掉的对稿"
    posted = asyncio.Event()
    release_post = asyncio.Event()
    cancel_checked = asyncio.Event()
    resume_insert = asyncio.Event()
    remote: dict[str, dict] = {}
    deleted: list[str] = []
    check_results: list[bool] = []
    push_task: asyncio.Task[bool] | None = None
    pull_task: asyncio.Task[dict[str, int]] | None = None

    orig_absorb = gcal._absorb_inflight_cancel

    async def pause_after_cancel_check(conn, account: str, cal_id: str, ev: dict) -> bool:
        absorbed = await orig_absorb(conn, account, cal_id, ev)
        if ev.get("event_id") == "interleaved-remote-7" and not cancel_checked.is_set():
            check_results.append(absorbed)
            cancel_checked.set()
            await resume_insert.wait()
        return absorbed

    monkeypatch.setattr(gcal, "_absorb_inflight_cancel", pause_after_cancel_check)

    async def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "POST" and path == "/calendar/v3/calendars/primary/events":
            body = json.loads(request.content.decode())
            remote["interleaved-remote-7"] = {
                "id": "interleaved-remote-7",
                "status": "confirmed",
                "summary": body.get("summary") or "",
                "location": body.get("location") or "",
                "description": body.get("description") or "",
                "start": body["start"],
                "end": body["end"],
                "iCalUID": body.get("iCalUID") or "user@example.com",
                "extendedProperties": body.get("extendedProperties") or {},
                "htmlLink": "https://calendar.google.com/event?eid=interleaved7",
                "updated": "2026-11-14T02:03:04Z",
                "organizer": {"self": True, "email": "me@example.com"},
            }
            posted.set()
            await release_post.wait()
            raise httpx.ReadError("创建响应丢失")
        if request.method == "GET" and path == "/calendar/v3/calendars/primary/events":
            if request.url.params.get("privateExtendedProperty"):
                want = request.url.params.get("privateExtendedProperty").split("=", 1)[1]
                items = [e for e in remote.values()
                         if (e.get("extendedProperties") or {}).get("private", {}).get("hakoniwaUid") == want and e.get("status") != "cancelled"]
                return httpx.Response(200, json={"items": items})
            return httpx.Response(200, json={"items": list(remote.values()), "nextSyncToken": "tok-interleaved-7"})
        if request.method == "DELETE" and path.startswith("/calendar/v3/calendars/primary/events/"):
            eid = path.rsplit("/", 1)[-1]
            if eid not in remote:
                return httpx.Response(404, json={"error": {"message": "not found"}})
            remote.pop(eid, None)
            deleted.append(eid)
            return httpx.Response(204)
        return httpx.Response(404, json={"error": {"message": "no such call"}})

    remote_rid = "me@example.com/primary/interleaved-remote-7"
    async with pool.acquire() as push_conn, pool.acquire() as pull_conn:
        try:
            _note, undo, _meta = await gcal.write_local(
                push_conn, sealer, {"title": title, "date": "2026-11-23", "time": "14:00", "note": "交错窗口"},
            )
            rid = undo["id"]
            uid = undo["uid"]

            async def run_push() -> bool:
                row = await push_conn.fetchrow("SELECT * FROM calendar_events WHERE id=$1", rid)
                async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
                    return await gcal._push_row_to_google(
                        push_conn, sealer, http, {}, "me@example.com", row, "Asia/Tokyo",
                    )

            async def run_pull(bootstrap: bool) -> dict[str, int]:
                async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
                    return await gcal.sync_calendar(
                        pull_conn, sealer, http, {}, "me@example.com",
                        {"id": "primary", "summary": "主日历"}, bootstrap=bootstrap,
                    )

            push_task = asyncio.create_task(run_push())
            await asyncio.wait_for(posted.wait(), timeout=5)
            assert "interleaved-remote-7" in remote

            pull_task = asyncio.create_task(run_pull(bootstrap=True))
            await asyncio.wait_for(cancel_checked.wait(), timeout=5)
            # 停在「取消查询已经返回还没撤销、插入还没执行」这一刻
            assert check_results == [False]
            assert not pull_task.done()

            async with pool.acquire() as undo_conn:
                before_undo = await undo_conn.fetchrow(
                    "SELECT status, sync_state FROM calendar_events WHERE id=$1", rid,
                )
                assert before_undo["status"] == "confirmed" and before_undo["sync_state"] == "pushing"
                assert await undo_conn.fetchval("SELECT count(*) FROM calendar_events WHERE id=$1", remote_rid) == 0

                msg = await gcal.undo_local(undo_conn, sealer, undo)
                assert "撤掉了" in msg
                queued = await undo_conn.fetchrow(
                    "SELECT status, sync_state FROM calendar_events WHERE id=$1", rid,
                )
                assert queued["status"] == "cancelled" and queued["sync_state"] == "pending_delete"

            release_post.set()
            assert (await asyncio.wait_for(push_task, timeout=5)) is False
            assert deleted == ["interleaved-remote-7"]
            assert "interleaved-remote-7" not in remote

            async with pool.acquire() as check_conn:
                settled = await check_conn.fetchrow(
                    "SELECT id, status, sync_state, account, uid FROM calendar_events WHERE id=$1", rid,
                )
                assert settled["status"] == "cancelled" and settled["sync_state"] == "synced"
                assert settled["account"] == gcal.LOCAL_ACCOUNT and settled["uid"] == uid
                # 清理已经走完，之前那次拉取仍停在插入前
                assert await check_conn.fetchval("SELECT count(*) FROM calendar_events WHERE id=$1", remote_rid) == 0
                assert not pull_task.done()

            # 放行之前那次拉取继续执行插入
            resume_insert.set()
            await asyncio.wait_for(pull_task, timeout=5)

            async with pool.acquire() as check_conn:
                shown = await gcal.agenda(check_conn, sealer, date(2026, 11, 23), 1, "Asia/Tokyo")
                assert all(e["summary"] != title for e in shown)
                assert await check_conn.fetchval("SELECT count(*) FROM calendar_events WHERE status <> 'cancelled'") == 0
                assert await check_conn.fetchval("SELECT count(*) FROM calendar_events WHERE id=$1", remote_rid) == 0
                kept = await check_conn.fetchrow(
                    "SELECT id, status, sync_state, account FROM calendar_events WHERE uid=$1", uid,
                )
                assert kept["id"] == rid and kept["account"] == gcal.LOCAL_ACCOUNT
                assert kept["status"] == "cancelled" and kept["sync_state"] == "synced"

            # 再拉取一轮，远端已删掉的那条也不能再被拉回来显示
            await run_pull(bootstrap=False)
            async with pool.acquire() as check_conn:
                again = await gcal.agenda(check_conn, sealer, date(2026, 11, 23), 1, "Asia/Tokyo")
                assert all(e["summary"] != title for e in again)
                assert await check_conn.fetchval("SELECT count(*) FROM calendar_events WHERE status <> 'cancelled'") == 0
                assert await check_conn.fetchval("SELECT count(*) FROM calendar_events WHERE id=$1", remote_rid) == 0
        finally:
            release_post.set()
            resume_insert.set()
            for t in (push_task, pull_task):
                if t is not None and not t.done():
                    t.cancel()
                    try:
                        await t
                    except (asyncio.CancelledError, Exception):
                        pass



_SHORT_REMOTE_ID = "k7m2p"


def _rejects_client_event_id(remote: dict, posts: list) -> httpx.MockTransport:
    """2026-11-16 早上线上的规矩：自填的 32 位编号 → 400「Invalid resource id value」；
    不带编号就由对方生成短编号。已有的短编号再拿去建 → 409。按 hakoniwaUid 查得回同一条。"""

    async def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "POST" and path == "/calendar/v3/calendars/primary/events":
            body = json.loads(request.content.decode() or "{}")
            posts.append(body)
            supplied = str(body.get("id") or "")
            if len(supplied) == 32:
                return httpx.Response(400, json={"error": {"code": 400, "message": "Invalid resource id value."}})
            eid = supplied or _SHORT_REMOTE_ID
            if eid in remote:
                return httpx.Response(409, json={"error": {"code": 409, "message": "The requested identifier already exists."}})
            remote[eid] = {
                "id": eid, "status": "confirmed", "summary": body.get("summary") or "",
                "start": body.get("start") or {}, "end": body.get("end") or {},
                "iCalUID": body.get("iCalUID") or f"{eid}@google.com",
                "extendedProperties": body.get("extendedProperties") or {},
                "htmlLink": f"https://calendar.google.com/event?eid={eid}",
                "updated": "2026-11-16T07:00:00Z",
                "organizer": {"self": True, "email": "me@example.com"},
            }
            return httpx.Response(200, json=remote[eid])
        if request.method == "GET" and path == "/calendar/v3/users/me/calendarList":
            return httpx.Response(200, json={"items": [{"id": "primary", "summary": "主日历", "selected": True}]})
        if request.method == "GET" and path == "/calendar/v3/calendars/primary/events":
            if request.url.params.get("privateExtendedProperty"):
                want = request.url.params.get("privateExtendedProperty").split("=", 1)[1]
                items = [e for e in remote.values()
                         if (e.get("extendedProperties") or {}).get("private", {}).get("hakoniwaUid") == want
                         and e.get("status") != "cancelled"]
                return httpx.Response(200, json={"items": items})
            return httpx.Response(200, json={"items": list(remote.values()), "nextSyncToken": "tok-after-create"})
        if request.method == "GET" and path.startswith("/calendar/v3/calendars/primary/events/"):
            eid = path.rsplit("/", 1)[-1]
            return httpx.Response(200, json=remote[eid]) if eid in remote else httpx.Response(404, json={"error": {"message": "not found"}})
        return httpx.Response(404, json={"error": {"message": "no such call"}})

    return httpx.MockTransport(handler)


@pytest.mark.asyncio(loop_scope="session")
async def test_new_schedule_push_uses_remote_short_id_and_the_account_round_succeeds(pool, clean, settings, monkeypatch):
    """回归：自填的 32 位编号会被拒，对方生成的短编号可以。

    11-15 起创建请求带上本地那条 32 位编号，对方回 400。只要还有一条待推，能写的账号整轮同步都失败。
    现在创建不带编号，扩展属性照旧留着；整轮同步把这条推上去，主键换成对方的短编号，uid 还是原来的。
    """
    from hakoniwa import google_oauth

    sealer = _sealer(settings)
    async with pool.acquire() as c:
        _note, undo, _meta = await gcal.write_local(c, sealer, {"title": "和导师对稿", "date": "2026-11-21", "time": "10:00"})
        row = await c.fetchrow("SELECT event_id, uid FROM calendar_events WHERE id=$1", undo["id"])
        assert len(row["event_id"]) == 32 and row["uid"] == undo["uid"]
        await c.execute(
            """INSERT INTO mail_accounts(email, refresh_token, scope, connected_by)
               VALUES ('me@example.com', $1, $2, 'owner:test')""",
            sealer.seal("rt"), gcal.WRITE_SCOPE,
        )

    probe_remote: dict = {}
    probe_posts: list = []
    async with httpx.AsyncClient(transport=_rejects_client_event_id(probe_remote, probe_posts)) as http:
        bad = await http.post(
            f"{gcal.API}/calendars/primary/events",
            json={"id": row["event_id"], "summary": "自填编号", "start": {"date": "2026-11-21"}, "end": {"date": "2026-11-22"}},
        )
        assert bad.status_code == 400 and "Invalid resource id value" in bad.text
        good = await http.post(
            f"{gcal.API}/calendars/primary/events",
            json={
                "summary": "对方编号", "iCalUID": undo["uid"],
                "extendedProperties": {"private": {"hakoniwaUid": undo["uid"]}},
                "start": {"date": "2026-11-21"}, "end": {"date": "2026-11-22"},
            },
        )
        assert good.status_code == 200
        assert good.json()["id"] == _SHORT_REMOTE_ID and len(good.json()["id"]) < 32

    async def load_client(conn, sealer_):
        return object()

    async def access_token(http, client, refresh):
        return "tok"

    monkeypatch.setattr(google_oauth, "load_client", load_client)
    monkeypatch.setattr(google_oauth, "access_token", access_token)
    remote: dict = {}
    posts: list = []
    async with httpx.AsyncClient(transport=_rejects_client_event_id(remote, posts)) as http:
        out = await gcal.sync(pool, sealer, http)
    account = out["me@example.com"]
    assert isinstance(account, dict) and account["pushed"] == 1 and account["calendars"] == 1
    assert len(posts) == 1 and "id" not in posts[0]
    assert posts[0]["iCalUID"] == undo["uid"]
    assert posts[0]["extendedProperties"]["private"]["hakoniwaUid"] == undo["uid"]
    assert list(remote) == [_SHORT_REMOTE_ID]
    async with pool.acquire() as c:
        pushed = await c.fetchrow(
            "SELECT id, event_id, uid, sync_state, account FROM calendar_events WHERE uid=$1", undo["uid"],
        )
        assert pushed["event_id"] == _SHORT_REMOTE_ID
        assert pushed["id"] == f"me@example.com/primary/{_SHORT_REMOTE_ID}"
        assert pushed["uid"] == undo["uid"] and pushed["sync_state"] == "synced"
        assert pushed["account"] == "me@example.com"
        assert await c.fetchval("SELECT count(*) FROM calendar_events WHERE uid=$1", undo["uid"]) == 1


@pytest.mark.asyncio(loop_scope="session")
async def test_lost_create_is_adopted_by_schedule_uid(pool, clean, settings):
    """创建其实成功了、响应丢了。对方编号是它自己生成的短编号，不是本地那条 32 位。

    下一轮按日程自己的 uid 认回这一条，不再发创建，也不建第二条。
    """
    sealer = _sealer(settings)
    posts: list = []
    async with pool.acquire() as c:
        _note, undo, _meta = await gcal.write_local(c, sealer, {"title": "交稿", "date": "2026-11-22"})
        row = await c.fetchrow("SELECT * FROM calendar_events WHERE id=$1", undo["id"])
        assert len(row["event_id"]) == 32
        remote = {
            _SHORT_REMOTE_ID: {
                "id": _SHORT_REMOTE_ID, "status": "confirmed", "summary": "交稿",
                "start": {"date": "2026-11-22"}, "end": {"date": "2026-11-23"},
                "iCalUID": undo["uid"],
                "extendedProperties": {"private": {"hakoniwaUid": undo["uid"]}},
                "htmlLink": f"https://calendar.google.com/event?eid={_SHORT_REMOTE_ID}",
                "updated": "2026-11-16T07:00:00Z",
                "organizer": {"self": True, "email": "me@example.com"},
            },
        }
        async with httpx.AsyncClient(transport=_rejects_client_event_id(remote, posts)) as http:
            assert await gcal._push_row_to_google(c, sealer, http, {}, "me@example.com", row, "Asia/Tokyo") is True
        assert posts == [] and list(remote) == [_SHORT_REMOTE_ID]
        got = await c.fetchrow("SELECT id, event_id, uid, sync_state FROM calendar_events WHERE uid=$1", undo["uid"])
        assert got["event_id"] == _SHORT_REMOTE_ID
        assert got["id"] == f"me@example.com/primary/{_SHORT_REMOTE_ID}"
        assert got["uid"] == undo["uid"] and got["sync_state"] == "synced"
        assert await c.fetchval("SELECT count(*) FROM calendar_events WHERE uid=$1", undo["uid"]) == 1
