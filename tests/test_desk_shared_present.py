"""Isolated shared present: browse-first must not decide what chat knows."""
from datetime import date
from types import SimpleNamespace

import httpx
import pytest

from hakoniwa import living_desk, nijika_bridge
from hakoniwa.nenrin import NenrinClient
from hakoniwa.seal import Sealer
from fakes import FakeNenrin
from test_desk_morning import _her_desk, jst


@pytest.mark.asyncio(loop_scope="session")
async def test_shared_present_crosses_morning_before_home(pool, clean, settings):
    sealer=Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        at=jst(15,6,30)
        await _her_desk(conn,sealer,mode="evening",at=jst(14,20))
        before=await nijika_bridge._build_pulse_header(conn,SimpleNamespace(sealer=sealer),now_dt=at)
        home=await living_desk.get_desk_snapshot(conn,sealer,today_d=at.date(),now_dt=at)
        assert home["mode"]=="morning"
        assert home["manifest"]["lead_compass"]["title"]!="今晚只把立牌寄掉就行"
        assert "台面：morning" in before and "今晚只把立牌寄掉就行" not in before,before


@pytest.mark.asyncio(loop_scope="session")
async def test_shared_due_is_available_in_cold_chat_without_home(pool, clean, settings, monkeypatch):
    sealer=Sealer(settings.seal_key.get_secret_value())
    nenrin=NenrinClient(settings,transport=httpx.MockTransport(FakeNenrin().handler))
    monkeypatch.setattr(living_desk,"_renewal_cache",dict(day=None,at=0.0,items=[]))
    now=jst(15,7)
    async with pool.acquire() as conn:
        cold=await nijika_bridge._build_pulse_header(conn,SimpleNamespace(sealer=sealer,nenrin=nenrin),now_dt=now)
        after=await living_desk.build_due_soon(conn,sealer,now.date(),nenrin=nenrin)
        assert any(x["title"]=="ChatGPT Team" for x in after),after
        assert "ChatGPT Team" in cold,cold


@pytest.mark.asyncio(loop_scope="session")
async def test_distinct_renewals_with_equal_display_names_are_not_one(pool, clean, settings):
    sealer=Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        await conn.execute("""INSERT INTO manual_subscriptions(service,plan,amount,currency,period,next_renewal)
              VALUES ('品牌甲','代码助手',10,'JPY','month','2026-11-16'),
                     ('品牌甲','团队存储',20,'JPY','month','2026-11-17')""")
        cards=await living_desk.build_due_soon(conn,sealer,date(2026,11,15))
        assert [c["date"] for c in cards if c["title"].startswith("品牌甲")]==["2026-11-16","2026-11-17"],cards


@pytest.mark.asyncio(loop_scope="session")
async def test_paused_renewal_stays_local_to_one_period_and_offline_is_unknown(pool, clean, settings, monkeypatch):
    sealer=Sealer(settings.seal_key.get_secret_value())

    async def connection_fail(*_):
        raise RuntimeError("synthetic offline source")

    off=SimpleNamespace(graph=connection_fail)
    monkeypatch.setattr(living_desk,"_renewal_cache",dict(day=None,at=0.0,items=[]))
    now=jst(15,7)
    async with pool.acquire() as conn:
        await conn.execute("""INSERT INTO manual_subscriptions(service,plan,amount,currency,period,next_renewal)
              VALUES ('品牌乙','甲',10,'JPY','month','2026-11-16'),('品牌乙','乙',10,'JPY','month','2026-11-16')""")
        initial=await living_desk.read_due_present(conn,sealer,now.date(),nenrin=off,now_dt=now)
        assert initial["renewal_source"]=="unknown"
        cards=initial["items"]
        assert len(cards)==2 and cards[0]["key"]!=cards[1]["key"]
        await living_desk.dismiss_desk_whisper(conn,sealer,keys=cards[0]["key"],now_dt=now)
        home=await living_desk.read_due_present(conn,sealer,now.date(),nenrin=off,now_dt=now)
        chat=await nijika_bridge._build_pulse_header(conn,SimpleNamespace(sealer=sealer,nenrin=off),now_dt=now)
        assert home["items"]==cards[1:]
        assert "年轮续费数据未核实" in chat
        assert cards[0]["title"] not in chat and cards[1]["title"] in chat


@pytest.mark.asyncio(loop_scope="session")
async def test_marked_desk_card_only_suppresses_its_matching_due_in_private_projection(pool, clean, settings):
    sealer=Sealer(settings.seal_key.get_secret_value())
    now=jst(15,8)
    async with pool.acquire() as conn:
        await conn.execute("""INSERT INTO manual_subscriptions(service,plan,amount,currency,period,next_renewal)
               VALUES ('品牌丙','工作区',10,'JPY','month','2026-11-16'),('品牌丙','写作',20,'JPY','month','2026-11-17')""")
        before=(await living_desk.read_due_present(conn,sealer,now.date(),now_dt=now))["items"]
        await living_desk.update_desk_manifest(conn,sealer,manifest={"lead_compass":{
            "id":"lead-with-due","title":"这里不写品牌或续费日期",
            "evidence_refs":[{"kind":"due","id":before[0]["key"],"label":"关联原件"}],
        },"curated_cards":[]},mode="morning",reason_note="",actor="nijika",today_d=now.date())
        await living_desk.mark_card(conn,sealer,card_id="lead-with-due",verdict="done",today_d=now.date())
        snapshot=await living_desk.get_desk_snapshot(conn,sealer,today_d=now.date(),now_dt=now)
        assert "marked_due_keys" not in snapshot and "marked_due_keys" not in living_desk.desk_patch_payload(snapshot)
        assert (await living_desk.read_due_present(conn,sealer,now.date(),now_dt=now))["items"]==before[1:]


@pytest.mark.asyncio(loop_scope="session")
async def test_same_day_same_name_account_renewals_remain_separate_and_fetch_only_due_dates(pool, clean, settings, monkeypatch):
    from hakoniwa import views

    sealer = Sealer(settings.seal_key.get_secret_value())
    now = jst(15, 7)
    graph = [
        {"id": 600, "type": "account", "name": "合成同名订阅", "cur": {
            "account.renews_on": [{"value": "2026-11-16", "evidence_date": "2026-11-15"}]}},
        {"id": 601, "type": "account", "name": "合成同名订阅", "cur": {
            "account.renews_on": [{"value": "2026-11-16", "evidence_date": "2026-11-15"}]}},
    ]
    requested = []

    def nenrin_reply(req):
        assert req.url.path == "/v1/graph"
        requested.append(dict(req.url.params))
        return httpx.Response(200, json={"entities": graph})

    nenrin = NenrinClient(settings, transport=httpx.MockTransport(nenrin_reply))
    monkeypatch.setattr(living_desk, "_renewal_cache", dict(day=None, at=0.0, items=[]))
    async with pool.acquire() as conn:
        # 先开对话再开台面，两份账单不能因同名同日或图谱排序而合并。
        chat = await nijika_bridge._build_pulse_header(conn, SimpleNamespace(sealer=sealer, nenrin=nenrin), now_dt=now)
        home = await living_desk.read_due_present(conn, sealer, now.date(), nenrin=nenrin, now_dt=now)
        relevant = [i for i in home["items"] if i["title"] == "合成同名订阅"]
        assert [i["key"] for i in relevant] == [
            "due:nenrin_account:2026-11-16:600",
            "due:nenrin_account:2026-11-16:601",
        ]
        assert chat.count("合成同名订阅") == 2
        # 正式资源页继续使用完整图谱，通用返回不对外暴露内部 ID。
        assert all("entity_id" not in i for i in views.resources(graph, now.date())["accounts"])
        await living_desk.dismiss_desk_whisper(conn, sealer, keys=[relevant[0]["key"]], now_dt=now)
        home = await living_desk.read_due_present(conn, sealer, now.date(), nenrin=nenrin, now_dt=now)
        chat_after = await nijika_bridge._build_pulse_header(conn, SimpleNamespace(sealer=sealer, nenrin=nenrin), now_dt=now)
        assert [i["key"] for i in home["items"] if i["title"] == "合成同名订阅"] == [relevant[1]["key"]]
        assert chat_after.count("合成同名订阅") == 1
    assert requested == [{"types": "account", "slots": "account.renews_on"}]


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("lag", ["old", "offline", "overnight"])
async def test_late_renewal_read_cannot_undo_recovery(pool, clean, settings, monkeypatch, lag):
    import asyncio
    from hakoniwa import desk_due

    # 今天甲暂不提示，乙仍要显示。另端先拿到订正后的乙，再收到旧请求的成功或离线回执。
    now = jst(16, 0, 0)
    first = jst(15, 23, 59) if lag == "overnight" else now
    cache = dict(day=None, at=0.0, items=[])
    monkeypatch.setattr(living_desk, "_renewal_cache", cache)
    clock = 100.0
    monkeypatch.setattr(desk_due, "monotonic", lambda: clock)
    sealer = Sealer(settings.seal_key.get_secret_value())
    pending, release = asyncio.Event(), asyncio.Event()

    def graph(due):
        return [{"id": i, "type": "account", "name": "合成同名续费", "cur": {
            "account.renews_on": [{"value": on, "evidence_date": "2026-11-15"}]}}
                for i, on in [(600, "2026-11-16"), (601, due)]]

    async def read_old(*_):
        pending.set()
        await release.wait()
        if lag == "offline":
            raise OSError("offline")
        return graph("2026-11-16")

    async def read_new(*_):
        return graph("2026-11-17")

    async def disconnected(*_):
        raise OSError("offline")

    async with pool.acquire() as a, pool.acquire() as b:
        if lag != "overnight":
            await living_desk.dismiss_desk_whisper(
                b, sealer, keys="due:nenrin_account:2026-11-16:600", now_dt=now)
        async def home(c, at, source):
            return await living_desk.read_due_present(
                c, sealer, at.date(), nenrin=SimpleNamespace(graph=source), now_dt=at)

        slow = asyncio.create_task(home(a, first, read_old))
        await asyncio.wait_for(pending.wait(), 1)
        clock += 0.01
        try:
            updated = await home(b, now, read_new)
        finally:
            release.set()
        late = await slow
        end = await home(b, now, disconnected)
        expected = ["due:nenrin_account:2026-11-17:601"]
        if lag == "overnight":
            expected.insert(0, "due:nenrin_account:2026-11-16:600")
        for sample in [updated, end] + ([] if lag == "overnight" else [late]):
            assert sample["renewal_source"] == "current"
            assert [item["key"] for item in sample["items"]] == expected
        clock += desk_due.RENEWAL_CACHE_SECONDS + 1
        stale = await home(a, now, disconnected)
        assert stale["renewal_source"] == "stale"
        assert [item["key"] for item in stale["items"]] == expected
        env = SimpleNamespace(sealer=sealer, nenrin=SimpleNamespace(graph=disconnected))
        chat = await nijika_bridge._build_pulse_header(a, env, now_dt=now)
        assert "沿用上次记录" in chat and "合成同名续费 明天续费" in chat
        recovered = await home(b, now, read_new)
        assert recovered["renewal_source"] == "current" and recovered["items"] == updated["items"]
        assert "沿用上次记录" not in await nijika_bridge._build_pulse_header(b, env, now_dt=now)


@pytest.mark.asyncio(loop_scope="session")
async def test_calendar_first_chat_distinguishes_overnight_and_cached_schedule(pool, clean, settings):
    from hakoniwa import gcal

    now = jst(15, 0, 10)
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        await conn.execute("""INSERT INTO calendar_events(id, account, calendar_id, event_id, summary, start_at, end_at)
            VALUES ('lab','local','primary','lab',$1,$2,$3)""", sealer.seal("跨夜排练"), jst(14, 23, 45), jst(15, 1))
        cold = await nijika_bridge._build_pulse_header(conn, sealer, now_dt=now)
        assert "昨天 23:45 开始，进行中至 01:00 跨夜排练" in cold and "外部日历未核实" in cold
        await conn.execute("""INSERT INTO mail_accounts(email, refresh_token, scope, connected_by)
            VALUES ('lab@example.invalid','synthetic',$1,'test')""", gcal.SCOPE)
        await conn.execute("""INSERT INTO calendar_sync(account,calendar_id,last_sync)
            VALUES ('lab@example.invalid','primary',$1), ('lab@example.invalid','secondary',$2)""", now, jst(14, 15))
        old = await nijika_bridge._build_pulse_header(conn, sealer, now_dt=now)
        assert "外部日历沿用上次" in old
        assert await gcal.pulse_source(conn, now) == "stale"
        await conn.execute("UPDATE calendar_sync SET last_sync=$1", now)
        assert await gcal.pulse_source(conn, now) == "current"
        fresh = await nijika_bridge._build_pulse_header(conn, sealer, now_dt=now)
        assert "外部日历沿用上次" not in fresh and "跨夜排练" in fresh
