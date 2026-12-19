"""计划阶段 3.2：她查任意日期范围的日程。hakoniwa_list(collection="calendar", since, until) 给每天的日程和标记。
以前遇到日历只报「日程不是集合：查用 calendar 工具」，而这个工具并不存在：2026-11-16 评测里她因此答「读日程的口子没通」。"""

from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
import pytest
from starlette.testclient import TestClient

from hakoniwa import domains, nenrin, server
from hakoniwa.auth import create_key
from hakoniwa.seal import Sealer

from fakes import FakeNenrin
from test_mcp import call

TZ = ZoneInfo("Asia/Tokyo")


@pytest.mark.asyncio(loop_scope="session")
async def test_calendar_range_through_hakoniwa_list(pool, clean, settings, monkeypatch):
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    sealer = Sealer(settings.seal_key.get_secret_value())
    today = datetime.now(TZ).date()
    wed = today + timedelta(days=(2 - today.weekday()) % 7 + 7)          # 下周三
    async with pool.acquire() as c:
        reader = await create_key(c, "reader", ["read"])
        her = await create_key(c, "her", ["read", "sealed", "nijika"])
        for eid, title, day, hour in (("lab", "研究室组会", wed, 15), ("gym", "健身房", wed + timedelta(days=1), 19), ("old", "上个月的牙医", today - timedelta(days=30), 10)):
            start = datetime(day.year, day.month, day.day, hour, tzinfo=TZ)
            await c.execute("""INSERT INTO calendar_events(id, account, calendar_id, event_id, summary, location, start_at, end_at, sync_state, source_kind, organizer_self)
                               VALUES ($1, 'me@example.com', 'primary', $2, $3, $4, $5, $6, 'synced', 'gcal', false)""",
                            f"me@example.com/primary/{eid}", eid, sealer.seal(title), sealer.seal("大学 3 号馆") if eid == "lab" else "",
                            start, start + timedelta(hours=1))
        await c.execute("INSERT INTO people(name, birthday, created_by) VALUES ($1, $2, 'test')", "阿肥", wed.strftime("%m-%d"))
    with TestClient(server.build_app(settings)) as tc:
        st, out = call(tc, her, "hakoniwa_list", {"collection": "calendar", "since": wed.isoformat(), "until": wed.isoformat()})
        assert st == "ok", out
        assert [d["date"] for d in out["days"]] == [wed.isoformat()] and out["days"][0]["weekday"] == "周三"
        ev = out["days"][0]["events"][0]
        assert ev["title"] == "研究室组会" and ev["start_time"] == "15:00" and ev["location"] == "大学 3 号馆"
        assert ev["id"] == "lab" and "Google" in ev["readonly"]   # 计划 4.2：改删认这个 id；从 Google 同步来的标只读
        assert ev["sync"] == "从 Google 日历来的"                    # 评测 S4：她能查到这件到没到 Google
        assert any(m["title"] == "阿肥 生日" for m in out["days"][0]["marks"])           # 有 sealed：生日这类标记也给
        st, week = call(tc, her, "hakoniwa_list", {"collection": "日程", "since": wed.isoformat(), "until": (wed + timedelta(days=6)).isoformat()})
        assert [e["title"] for d in week["days"] for e in d["events"]] == ["研究室组会", "健身房"]
        st, past = call(tc, her, "hakoniwa_list", {"collection": "schedule", "since": (today - timedelta(days=31)).isoformat(), "until": (today - timedelta(days=29)).isoformat()})
        assert [e["title"] for d in past["days"] for e in d["events"]] == ["上个月的牙医"]   # 过去的也查得到
        st, dflt = call(tc, her, "hakoniwa_list", {"collection": "calendar"})               # 不给日期：从今天起 7 天
        assert dflt["since"] == today.isoformat() and dflt["until"] == (today + timedelta(days=6)).isoformat()
        st, ro = call(tc, reader, "hakoniwa_list", {"collection": "calendar", "since": wed.isoformat(), "until": wed.isoformat()})
        assert st == "ok" and ro["days"][0]["events"][0]["title"] == "研究室组会" and ro["days"][0]["marks"] == []   # 没有 sealed：只给日程
        st, err = call(tc, her, "hakoniwa_list", {"collection": "calendar", "since": "2026-01-01", "until": "2026-06-01"})
        assert st == "error" and "62 天" in err
    # 记一件新的：提示指向真的存在的路
    with pytest.raises(domains.Invalid) as exc:
        domains.get_collection("calendar")
    assert "hakoniwa_list" in str(exc.value) and "schedule_add" in str(exc.value) and "calendar 工具" not in str(exc.value)


def test_sync_words_say_where_an_event_is():
    from hakoniwa.mcp_tools import _sync_words
    assert _sync_words({"source_kind": "local", "sync_state": "pending_push", "account": "local"}) == "排着队，还没推到 Google"
    assert _sync_words({"source_kind": "local", "sync_state": "synced", "account": "me@example.com"}) == "已经在 Google 日历上了"
    assert _sync_words({"source_kind": "local", "sync_state": "local_only", "account": "local"}) == "只在箱庭，不推到 Google"
    assert _sync_words({"source_kind": "gcal", "sync_state": "synced", "account": "me@example.com"}) == "从 Google 日历来的"
