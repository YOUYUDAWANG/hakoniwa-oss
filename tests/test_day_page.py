"""日页：把过去的一天定稿成一份不再重算的记录。以后表改了、删了，那一天还读得到。"""

from __future__ import annotations

import json
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from hakoniwa import day_page, domains, server
from hakoniwa.brain import schedule
from hakoniwa.seal import Sealer

from test_butler import FakeLLM, make_brain
from test_daytalk import said

TZ = ZoneInfo("Asia/Tokyo")
DAY = date(2026, 11, 17)
NEXT_MORNING = datetime(2026, 11, 18, 4, 15, tzinfo=TZ)


def at(hour: int, minute: int = 0, day: date = DAY) -> datetime:
    return datetime.combine(day, time(hour, minute), TZ)


class Nenrin:
    """年轮的事实列表：新到旧。down=True 时连不上。"""

    def __init__(self, facts: list[dict] | None = None, down: bool = False):
        self.rows, self.down = facts or [], down

    async def facts(self, categories=None, project=None, limit: int = 500):
        if self.down:
            raise RuntimeError("年轮连不上")
        return self.rows[:limit]


async def seed_day(pool, sealer) -> None:
    await said(pool, sealer, "我想要很多年后也能够回想起今天这一天", at(21, 40))
    await said(pool, sealer, "【验收】这句是 agent 借对话框发的", at(21, 50))
    await said(pool, sealer, "睡前还在听歌，算今天", at(23, 30, DAY))
    async with pool.acquire() as c:
        await domains.create(c, domains.COLLECTIONS["life_events"], {"on_date": DAY.isoformat(), "title": "给箱庭加了一条愿景", "kind": "里程碑",
                                                                    "detail": "想让每一天都留得住"}, sealer, "test", "fixture")
        await domains.create(c, domains.COLLECTIONS["transactions"], {"on_date": DAY.isoformat(), "direction": "支出", "amount": 680, "currency": "JPY",
                                                                     "category": "餐饮", "merchant": "松屋", "owner": "个人"}, sealer, "test", "fixture")
        await domains.create(c, domains.COLLECTIONS["transactions"], {"on_date": DAY.isoformat(), "direction": "支出", "amount": 52000, "currency": "JPY",
                                                                     "category": "公司经营", "merchant": "进货", "owner": "公司"}, sealer, "test", "fixture")
        await c.execute("""INSERT INTO music_plays(owner, play_id, song_id, title, artist, album, reason, outcome, started_at)
                           VALUES ('o', 'p1', 's1', 'Nevermore', '理芽', '', 'ended', 'finished', $1),
                                  ('o', 'p2', 's1', 'Nevermore', '理芽', '', 'ended', 'finished', $2),
                                  ('o', 'p3', 's2', '第二天的歌', 'x', '', 'ended', 'finished', $3)""",
                        at(22), at(23), at(9, 0, DAY + timedelta(days=1)))
        from hakoniwa import media_shadow_events
        for pid, sid, title, artist, ts in (
            ("p1", "s1", "Nevermore", "理芽", at(22)),
            ("p2", "s1", "Nevermore", "理芽", at(23)),
            ("p3", "s2", "第二天的歌", "x", at(9, 0, DAY + timedelta(days=1))),
        ):
            await media_shadow_events.emit_music_play(
                c, play_id=pid, song_id=sid, title=title, artist=artist,
                reason="ended", outcome="finished", started_at=ts, owner="o", sealer=sealer, actor="fixture",
            )
        await domains.create(c, domains.COLLECTIONS["health_metrics"], {"on_date": DAY.isoformat(), "kind": "步数", "value": 6200, "unit": "步"}, sealer, "test", "fixture")
        await c.execute("""INSERT INTO place_visits(client_id, arrived_at, departed_at, on_date, name, area, created_by)
                           VALUES ('v1', $1, $2, $3, $4, $5, 'test')""", at(13), at(15), DAY, sealer.seal("下北泽"), sealer.seal("世田谷区"))


def test_a_day_is_swept_after_it_ends_and_again_at_noon():
    assert day_page.due_slot(datetime(2026, 11, 18, 0, 5, tzinfo=TZ), TZ) is None          # 刚切日，最后几分钟的记录还在路上
    assert day_page.due_slot(datetime(2026, 11, 18, 0, 10, tzinfo=TZ), TZ) == "2026-11-18-am"
    assert day_page.due_slot(datetime(2026, 11, 18, 12, 10, tzinfo=TZ), TZ) == "2026-11-18-pm"
    assert day_page.due_slot(datetime(2026, 11, 18, 23, 59, tzinfo=TZ), TZ) == "2026-11-18-pm"
    assert schedule.slot("day_close", datetime(2026, 11, 18, 0, 30, tzinfo=TZ)) == "2026-11-17"  # 收的是刚过完的那一天
    assert schedule.slot("day_close", datetime(2026, 11, 18, 0, 29, tzinfo=TZ)) is None


@pytest.mark.asyncio(loop_scope="session")
async def test_frozen_day_keeps_his_words_and_outlives_the_tables(pool, clean, settings):
    """定稿把那天他说的话、经历、去过哪、听了什么原样存下；内容没变不出新版；后来把源表清了，这一天照样读得到。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    await seed_day(pool, sealer)
    async with pool.acquire() as c:
        with pytest.raises(ValueError):                                                  # 还没过完的一天不能定稿
            await day_page.freeze(c, sealer, settings, DAY, now=at(23))
        live = await day_page.view(c, sealer, settings, DAY, now=at(23))
        assert live["frozen"] is False and live["version"] == 0

        first = await day_page.freeze(c, sealer, settings, DAY, now=NEXT_MORNING)
        assert first == {"date": "2026-11-17", "version": 1, "changed": True}
        again = await day_page.freeze(c, sealer, settings, DAY, now=NEXT_MORNING + timedelta(hours=8))
        assert again == {"date": "2026-11-17", "version": 1, "changed": False}

        got = await day_page.view(c, sealer, settings, DAY, now=NEXT_MORNING)
        page = got["page"]
        assert got["frozen"] is True and got["versions"] == 1 and page["weekday"] == "周二"
        assert [w["text"] for w in page["words"]] == ["我想要很多年后也能够回想起今天这一天", "睡前还在听歌，算今天"]   # 验收那句不是他说的
        assert page["words"][0]["at"] == "21:40"
        assert page["events"] == [{"title": "给箱庭加了一条愿景", "kind": "里程碑", "detail": "想让每一天都留得住"}]
        assert page["places"] == [{"name": "下北泽", "area": "世田谷区", "arrived": "13:00", "departed": "15:00"}]
        assert page["music"] == {"plays": 2, "top": [{"title": "Nevermore", "artist": "理芽", "times": 2}]}   # 第二天上午的不算
        assert page["money"]["totals"] == {"支出": {"JPY": 680}} and [i["merchant"] for i in page["money"]["items"]] == ["松屋"]   # 公司的账不混进来
        assert page["unavailable"] == {"decided": "没接年轮"}                              # 没取到的照实写，不写成没有
        assert got["counts"]["words"] == 2 and got["counts"]["music"] == 2 and got["counts"]["body"] == 1
        assert await c.fetchval("SELECT jsonb_typeof(counts) FROM day_pages WHERE on_date = $1", DAY) == "object"   # 条数存成对象，查库时能直接按键取

        stored = await c.fetchval("SELECT payload FROM day_pages WHERE on_date = $1", DAY)
        assert stored.startswith("enc:v1:") and "回想起" not in stored                    # 存的是密文

        await c.execute("DELETE FROM music_plays")
        await c.execute("DELETE FROM life_events")
        await c.execute("DELETE FROM butler_runs")
        await day_page.freeze(c, sealer, settings, DAY, now=NEXT_MORNING + timedelta(hours=10))
        kept = await day_page.view(c, sealer, settings, DAY, now=datetime(2046, 11, 17, 12, tzinfo=TZ))
        assert kept["frozen"] is True and kept["page"] == page                             # 很多年后源表没了，读到的还是当时那一份


@pytest.mark.asyncio(loop_scope="session")
async def test_late_material_adds_a_version_and_a_bad_read_never_erases_one(pool, clean, settings):
    """晚到的日记让内容变了，出新的一版，旧版还在。回看时年轮连不上，沿用上一版里已经存下的，不出新版也不丢。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    await seed_day(pool, sealer)
    facts = [{"id": 9, "project": "年轮", "category": "verified", "text": "第二天的事", "evidence_date": "2026-11-18", "source_kind": "agent_report"},
             {"id": 7, "project": "箱庭", "category": "decision", "text": "给箱庭加了一条愿景：很多年后也能回想起今天", "evidence_date": "2026-11-17", "source_kind": "user_decision"},
             {"id": 6, "project": "箱庭", "category": "verified", "text": "查了日记为什么停了", "evidence_date": "2026-11-17", "source_kind": "verified_this_session"},
             {"id": 3, "project": "年轮", "category": "verified", "text": "前一天的事", "evidence_date": "2026-11-16", "source_kind": "agent_report"}]
    async with pool.acquire() as c:
        v1 = await day_page.freeze(c, sealer, settings, DAY, now=NEXT_MORNING, nenrin=Nenrin(down=True))
        assert v1["version"] == 1
        v2 = await day_page.freeze(c, sealer, settings, DAY, now=NEXT_MORNING, nenrin=Nenrin(facts))
        page = (await day_page.latest(c, sealer, DAY))["page"]
        assert v2 == {"date": "2026-11-17", "version": 2, "changed": True} and "unavailable" not in page
        assert page["decided"] == {"facts": 2, "by_project": {"箱庭": 2},
                                   "decisions": [{"project": "箱庭", "text": "给箱庭加了一条愿景：很多年后也能回想起今天"}]}

        await domains.create(c, domains.COLLECTIONS["journal"], {"on_date": DAY.isoformat(), "body": "今天想明白了一件事。", "tags": "聊天"}, sealer, "test", "fixture")
        v3 = await day_page.freeze(c, sealer, settings, DAY, now=NEXT_MORNING, nenrin=Nenrin(down=True))   # 年轮这次连不上
        got = await day_page.latest(c, sealer, DAY)
        assert v3["version"] == 3 and got["versions"] == 3
        assert got["page"]["journal"][0]["body"] == "今天想明白了一件事。"
        assert got["page"]["decided"] == page["decided"]
        assert got["page"]["retained_versions"] == {"decided": 2}
        assert "decided" in got["page"]["unavailable"]
        assert (await day_page.freeze(c, sealer, settings, DAY, now=NEXT_MORNING, nenrin=Nenrin(down=True)))["changed"] is False
        old = json.loads(sealer.open(await c.fetchval("SELECT payload FROM day_pages WHERE on_date = $1 AND version = 1", DAY)))
        assert old["journal"] == []                                                        # 旧版原样留着

        # 年轮一次只给最新的若干条：这一天排不到的时候不能当成「这一天什么都没定」
        newer = [{"id": 100 + i, "project": "箱庭", "category": "verified", "text": "后来的事", "evidence_date": "2026-11-20", "source_kind": "agent_report"}
                 for i in range(day_page.NENRIN_LIMIT)]
        await day_page.freeze(c, sealer, settings, DAY, now=NEXT_MORNING, nenrin=Nenrin(newer))
        assert (await day_page.latest(c, sealer, DAY))["page"]["retained_versions"] == {"decided": 2}


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("ambiguous", [False, True])
async def test_refreeze_links_an_old_journal_snapshot_only_to_a_proven_record(pool, clean, settings, ambiguous):
    sealer = Sealer(settings.seal_key.get_secret_value())
    journal = domains.COLLECTIONS["journal"]
    async with pool.acquire() as conn:
        original = {"on_date": DAY.isoformat(), "body": "修订前的正文", "tags": "聊天"}
        revised = await domains.create(conn, journal, original, sealer, "test", "fixture")
        other = await domains.create(conn, journal, original if ambiguous else (original | {"body": "另一篇日记"}),
                                     sealer, "test", "fixture")
        # 模拟曾经把同一天的日记封存进去、但还没记录来源 ID 的旧版本。
        legacy = await day_page.collect(conn, sealer, settings, DAY, now=NEXT_MORNING)
        for entry in legacy["journal"]:
            entry.pop("id")
        await conn.execute("INSERT INTO day_pages (on_date, version, payload, digest, counts) VALUES ($1, 1, $2, '', $3)",
                           DAY, sealer.seal(json.dumps(legacy)), day_page.counts(legacy))
        await domains.update(conn, journal, revised["id"], {"body": "修订后的正文"}, sealer, actor="test")
        await domains.delete(conn, journal, other["id"], actor="test")

        saved = await day_page.freeze(conn, sealer, settings, DAY, now=NEXT_MORNING)
        assert saved["changed"] and saved["version"] == 2
        got = await day_page.latest(conn, sealer, DAY)
        entries = got["page"]["journal"]
        if ambiguous:
            assert len(entries) == 3
            assert [entry["body"] for entry in entries if "id" not in entry] == [original["body"], original["body"]]
        else:
            assert got["counts"]["journal"] == 2
            assert {(entry["id"], entry["body"]) for entry in entries} == {
                (revised["id"], "修订后的正文"), (other["id"], "另一篇日记"),
            }
        assert (await day_page.freeze(conn, sealer, settings, DAY, now=NEXT_MORNING))["changed"] is False


def test_phone_only_and_measured_zero_are_not_missing_computer_time():
    assert day_page.counts({"screens": {"phone_minutes": 23}}) == {"phone_minutes": 23}
    assert day_page.counts({"screens": {"computer_minutes": 0, "phone_minutes": 0}}) == {
        "computer_minutes": 0, "phone_minutes": 0}


@pytest.mark.asyncio(loop_scope="session")
async def test_schema_one_page_is_read_without_rewriting_its_payload(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    payload = sealer.seal(json.dumps({"schema": 1, "date": DAY.isoformat(), "screens": {"phone_minutes": 23}, "schedule": []}))
    async with pool.acquire() as c:
        await c.execute("""INSERT INTO day_pages(on_date,version,payload,digest,counts)
            VALUES ($1,1,$2,'legacy','{"screens":0}')""", DAY, payload)
        got = await day_page.latest(c, sealer, DAY)
        assert got["counts"] == {"phone_minutes": 23, "known_schedule": 0}
        assert got["page"]["google_calendar_coverage"] == "unknown"
        assert await c.fetchval("SELECT payload FROM day_pages WHERE on_date=$1", DAY) == payload


@pytest.mark.asyncio(loop_scope="session")
async def test_review_shows_handmade_work_and_omits_song_art_from_live_and_legacy_days(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        works = []
        # 手作故意叫「曲绘」，自动作品故意用普通标题，避免测试能被按标题筛选蒙混通过。
        for title, author in [("曲绘·手绘明信片", "owner"), ("练习作品", "song_art")]:
            work_id = await c.fetchval(
                "INSERT INTO atelier_works(title, author) VALUES ($1, $2) RETURNING id", sealer.seal(title), author,
            )
            version_id = await c.fetchval(
                "INSERT INTO atelier_versions(work_id, segments, created_at) VALUES ($1, '', $2) RETURNING id", work_id, at(10),
            )
            image_id = await c.fetchval(
                "INSERT INTO atelier_images(version_id, content_type, image) VALUES ($1, 'image/png', ''::bytea) RETURNING id", version_id,
            )
            works.append({"work_id": work_id, "version_id": version_id, "title": title, "images": 1, "image_id": image_id})

        live = await day_page.view(c, sealer, settings, DAY, now=at(16))
        assert [d["title"] for d in live["page"]["drawn"]] == [works[0]["title"]]

        legacy = sealer.seal(json.dumps({"date": DAY.isoformat(), "drawn": works}))
        await c.execute("INSERT INTO day_pages(on_date,version,payload,digest) VALUES ($1,1,$2,'legacy')", DAY, legacy)
        frozen = await day_page.view(c, sealer, settings, DAY, now=NEXT_MORNING)
        assert frozen["page"]["drawn"] == [works[0]]
        assert frozen["counts"]["drawn"] == 1
        assert await c.fetchval("SELECT payload FROM day_pages WHERE on_date=$1", DAY) == legacy


@pytest.mark.asyncio(loop_scope="session")
async def test_observed_phone_zero_and_local_calendar_without_external_coverage(pool, clean, settings):
    from test_screen_time import _put
    from hakoniwa import caldav
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        for offset, hours, seconds in [(0, 1, 1380), (1, 24, 0)]:
            d = DAY + timedelta(days=offset)
            for h in range(hours):
                start = at(h, day=d)
                await _put(c, sealer, f"{offset}:{h}", "mac-collector", "screentime", start + timedelta(hours=1),
                           {"host": "iphone", "device": "test", "window_start": start.isoformat(), "active_seconds": seconds})
            got = await day_page.view(c, sealer, settings, d, now=NEXT_MORNING + timedelta(days=2))
            assert got["counts"]["phone_minutes"] == (23 if offset == 0 else 0)
            assert "computer_minutes" not in got["counts"]
        d = DAY + timedelta(days=2)
        await caldav.save_owner_event(c, sealer, title="虚构会面", start_at=at(10, day=d),
                                      end_at=at(11, day=d), all_day=False, sync_target="local")
        got = await day_page.view(c, sealer, settings, d, now=NEXT_MORNING + timedelta(days=2))
        assert got["page"]["schedule"][0]["title"] == "虚构会面"
        assert got["page"]["google_calendar_coverage"] == "unconfigured"


@pytest.mark.asyncio(loop_scope="session")
async def test_sweep_runs_once_per_slot_and_goes_back_a_week(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    await seed_day(pool, sealer)
    day_page._retry_after = None
    async with pool.acquire() as c:
        await c.execute("DELETE FROM settings WHERE key = $1", day_page.SWEEP_KEY)
    assert await day_page.sweep(pool, sealer, settings, datetime(2026, 11, 18, 0, 5, tzinfo=TZ)) is None      # 还没到点
    out = await day_page.sweep(pool, sealer, settings, NEXT_MORNING)
    assert out["slot"] == "2026-11-18-am" and out["failed"] == []
    assert [d["date"] for d in out["done"]] == [(DAY - timedelta(days=i)).isoformat() for i in range(day_page.RECHECK_DAYS)]
    assert await day_page.sweep(pool, sealer, settings, NEXT_MORNING + timedelta(minutes=1)) is None          # 这一期扫过了
    noon = await day_page.sweep(pool, sealer, settings, datetime(2026, 11, 18, 12, 15, tzinfo=TZ))
    assert noon["slot"] == "2026-11-18-pm" and not any(d["changed"] for d in noon["done"])                    # 中午再看一遍，没变就不出新版
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT count(*) FROM day_pages") == day_page.RECHECK_DAYS
        assert await c.fetchval("SELECT value FROM settings WHERE key = 'heartbeat.day-page'") == "2026-11-18-pm new=0"


@pytest.mark.asyncio(loop_scope="session")
async def test_closing_the_day_goes_to_her_with_the_material(pool, clean, settings):
    """每晚收尾：那一天有他说的话，就把材料连同任务交给她；这一期交过了不重复交；那一天什么都没有就不叫她。"""
    schedule._day_close_next = None
    brain, _ = await make_brain(pool, settings, FakeLLM(), today=date(2026, 11, 18), clock=time(4, 35))
    now = brain.now_fn()
    async with pool.acquire() as c:
        await c.execute("UPDATE nijika_bridge_state SET last_seen_at = now() WHERE id = 1")
    assert not [j for j, _, _ in await schedule.tick(brain, now, retire_legacy=True) if j == "day_close"]     # 那一天什么都没有

    await seed_day(pool, brain.sealer)
    schedule._day_close_next = None
    ran = [(j, s) for j, s, _ in await schedule.tick(brain, now + timedelta(minutes=1), retire_legacy=True) if j == "day_close"]
    assert ran == [("day_close", "2026-11-17")]
    async with pool.acquire() as c:
        text = brain.sealer.open(await c.fetchval("SELECT content FROM nijika_inbox WHERE task_kind = 'scheduled_job' AND job = 'day_close' ORDER BY id DESC LIMIT 1"))
        assert "write_techo" in text and "day_film" in text and "我想要很多年后也能够回想起今天这一天" in text and "下北泽" in text
        assert "这句是 agent 借对话框发的" not in text
    schedule._day_close_next = None
    assert not [j for j, _, _ in await schedule.tick(brain, now + timedelta(minutes=2), retire_legacy=True) if j == "day_close"]   # 已经在她那儿排着了


def test_day_page_endpoint(settings, pool, clean):
    from starlette.testclient import TestClient
    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True})), client=("127.0.0.1", 5000)) as tc:
        got = tc.get("/api/day-page?date=2026-11-17")
        assert got.status_code == 200 and got.json()["date"] == "2026-11-17" and "words" in got.json()["page"]
        assert tc.get("/api/day-page?date=昨天").status_code == 400
        only = tc.get("/api/day-page?date=2026-11-17&only=frozen").json()                 # 复盘页问的：没定稿就不现取
        assert only["frozen"] is False and only["page"] is None


@pytest.mark.asyncio(loop_scope="session")
async def test_utc_midnight_window_converts_to_user_timezone(pool, clean, settings):
    """回归（2026-11-25）：传入 UTC 时刻（对应东京次日 00:32 JST）时，due_slot / freeze / sweep / api_day_page 均按用户时区判定切日。"""
    from types import SimpleNamespace
    from starlette.applications import Starlette
    from starlette.responses import JSONResponse

    sealer = Sealer(settings.seal_key.get_secret_value())
    target_day = date(2026, 11, 24)
    utc_before_midnight = datetime(2026, 11, 24, 14, 59, 0, tzinfo=timezone.utc)   # 2026-11-24 23:59:00 JST
    utc_before_settle = datetime(2026, 11, 24, 15, 5, 0, tzinfo=timezone.utc)      # 2026-11-25 00:05:00 JST
    utc_now = datetime(2026, 11, 24, 15, 32, 23, tzinfo=timezone.utc)              # 2026-11-25 00:32:23 JST

    # 1) due_slot：先转用户时区再算 diary_date
    assert day_page.due_slot(utc_before_settle, TZ) is None
    assert day_page.due_slot(utc_now, TZ) == "2026-11-25-am"

    # 准备 2026-11-24 的日记与 3 条经历
    async with pool.acquire() as c:
        await domains.create(
            c, domains.COLLECTIONS["journal"],
            {"on_date": target_day.isoformat(), "body": "24日聊天日记全文", "tags": "聊天"},
            sealer, "nijika", "daytalk:2026-11-24",
        )
        for i in range(1, 4):
            await domains.create(
                c, domains.COLLECTIONS["life_events"],
                {"on_date": target_day.isoformat(), "title": f"24日经历{i}", "kind": "生活"},
                sealer, "nijika", "day_close",
            )

        # 2) freeze：东京 23:59 仍拒绝定稿；东京次日 00:32:23（以 UTC 传入）正常定稿
        with pytest.raises(ValueError, match="还没过完"):
            await day_page.freeze(c, sealer, settings, target_day, now=utc_before_midnight)
        frozen = await day_page.freeze(c, sealer, settings, target_day, now=utc_now)
        assert frozen == {"date": "2026-11-24", "version": 1, "changed": True}
        got = await day_page.latest(c, sealer, target_day)
        assert got is not None and got["counts"]["journal"] == 1 and got["counts"]["events"] == 3

        # 3) sweep：清空后以 UTC 时刻扫，应扫 2026-11-25-am 并成功定稿 2026-11-24（含日记与经历）
        await c.execute("DELETE FROM day_pages")
        await c.execute("DELETE FROM settings WHERE key = $1", day_page.SWEEP_KEY)

    day_page._retry_after = None
    swept = await day_page.sweep(pool, sealer, settings, utc_now)
    assert swept is not None and swept["slot"] == "2026-11-25-am" and swept["failed"] == []
    assert swept["done"][0] == {"date": "2026-11-24", "version": 1, "changed": True}
    async with pool.acquire() as c:
        after_sweep = await day_page.latest(c, sealer, target_day)
        assert after_sweep is not None and after_sweep["counts"]["journal"] == 1 and after_sweep["counts"]["events"] == 3

    # 4) api_day_page：now_fn 返回 UTC 时，不传 date 默认取东京次日 2026-11-25；查 2026-11-24 可读定稿
    def _passthru_api(_scope: str):
        def _dec(fn):
            async def _wrapped(request):
                return await fn(request, None)
            return _wrapped
        return _dec

    fake_state = SimpleNamespace(pool=pool, sealer=sealer, settings=settings, nenrin=None)
    routes = day_page.build_routes(
        api_wrap=_passthru_api,
        state=fake_state,
        json_fn=lambda code, data: JSONResponse(data, status_code=code),
        now_fn=lambda: utc_now,
    )
    app = Starlette(routes=routes)
    # 在同一事件循环内调用 ASGI 路由（避免 TestClient 另起 loop 与 session pool 冲突）
    import httpx
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        r_today = await client.get("/api/day-page")
        assert r_today.status_code == 200 and r_today.json()["date"] == "2026-11-25"
        r_yday = await client.get("/api/day-page?date=2026-11-24&only=frozen")
        assert r_yday.status_code == 200
        body = r_yday.json()
        assert body["frozen"] is True and body["counts"]["journal"] == 1 and body["counts"]["events"] == 3


@pytest.mark.asyncio(loop_scope="session")
async def test_day_page_money_totals_not_truncated_past_80_items(pool, clean, settings):
    """日页定稿：当天个人流水超过 80 笔时，totals 与 counts.money 必须计全天全量，items 仍保留前 80 笔。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        for i in range(85):
            await c.execute(
                """INSERT INTO transactions(on_date, direction, amount, currency, category, merchant, owner, book, note, created_by, source)
                   VALUES ($1, '支出', 100, 'JPY', '餐饮', $2, '个人', '个人收支', '', 'test', 'fixture')""",
                DAY, f"店{i}",
            )
        # 再插 1 笔非 JPY 支出作为第 86 笔，确保 80 笔以后的币种与金额都不会漏算
        await c.execute(
            """INSERT INTO transactions(on_date, direction, amount, currency, category, merchant, owner, book, note, created_by, source)
               VALUES ($1, '支出', 25, 'USD', '其他', '第86笔', '个人', '个人收支', '', 'test', 'fixture')""",
            DAY,
        )
        frozen = await day_page.freeze(c, sealer, settings, DAY, now=NEXT_MORNING)
        assert frozen["changed"] is True
        got = await day_page.view(c, sealer, settings, DAY, now=NEXT_MORNING)

    money = got["page"]["money"]
    assert money["totals"] == {"支出": {"JPY": 8500, "USD": 25}}
    assert len(money["items"]) == 80
    assert money["count"] == 86
    assert got["counts"]["money"] == 86


@pytest.mark.asyncio(loop_scope="session")
async def test_day_page_excludes_skipped_and_2s_transient_plays(pool, clean, settings):
    """回归（#13-5 前半 / #15-S5）：网页 2 秒秒切（skipped）与 2 秒关页/续播瞬时残片（partial, listened=2）
    不得计入人生日页与复盘手账「在听 ×N」；同时验证 plays_since 携带 listened 列。"""
    import uuid as _uuid

    from hakoniwa import media_shadow_events, music_history

    sealer = Sealer(settings.seal_key.get_secret_value())
    p1, p2, p3, p4 = str(_uuid.uuid4()), str(_uuid.uuid4()), str(_uuid.uuid4()), str(_uuid.uuid4())
    async with pool.acquire() as c:
        await c.execute(
            """INSERT INTO music_plays(owner, play_id, song_id, title, artist, album, duration, listened, position, reason, resumed, outcome, started_at, ended_at)
               VALUES ('owner', $1, 's-kessoku', '青春コンプレックス', '結束バンド', '結束バンド', 204, 202, 204, 'ended', false, 'finished', $5, $6),
                      ('owner', $2, 's-kessoku', '青春コンプレックス', '結束バンド', '結束バンド', 204, 2, 2, 'changed', false, 'skipped', $7, $8),
                      ('owner', $3, 's-kessoku', '青春コンプレックス', '結束バンド', '結束バンド', 204, 2, 2, 'closed', false, 'partial', $9, $10),
                      ('owner', $4, 's-other', '秒切路过曲', '某歌手', '', 180, 3, 95, 'changed', true, 'partial', $11, $12)""",
            p1, p2, p3, p4,
            at(19, 0), at(19, 3),
            at(19, 10), at(19, 10) + timedelta(seconds=2),
            at(19, 20), at(19, 20) + timedelta(seconds=2),
            at(19, 30), at(19, 30) + timedelta(seconds=3),
        )
        for pid, sid, title, artist, album, dur, lis, pos, reason, resumed, out, st_t, ed_t in (
            (p1, "s-kessoku", "青春コンプレックス", "結束バンド", "結束バンド", 204, 202, 204, "ended", False, "finished", at(19, 0), at(19, 3)),
            (p2, "s-kessoku", "青春コンプレックス", "結束バンド", "結束バンド", 204, 2, 2, "changed", False, "skipped", at(19, 10), at(19, 10) + timedelta(seconds=2)),
            (p3, "s-kessoku", "青春コンプレックス", "結束バンド", "結束バンド", 204, 2, 2, "closed", False, "partial", at(19, 20), at(19, 20) + timedelta(seconds=2)),
            (p4, "s-other", "秒切路过曲", "某歌手", "", 180, 3, 95, "changed", True, "partial", at(19, 30), at(19, 30) + timedelta(seconds=3)),
        ):
            await media_shadow_events.emit_music_play(
                c, play_id=pid, song_id=sid, title=title, artist=artist, album=album,
                duration=dur, listened=lis, position=pos, reason=reason, resumed=resumed,
                outcome=out, started_at=st_t, ended_at=ed_t, owner="owner", sealer=sealer, actor="fixture",
            )
        since_rows = await music_history.plays_since(c, "owner", at(0, 0))
        assert all("listened" in r for r in since_rows)

        live = await day_page.view(c, sealer, settings, DAY, now=at(21, 0))
        assert live["page"]["music"] == {
            "plays": 1,
            "top": [{"title": "青春コンプレックス", "artist": "結束バンド", "times": 1}],
        }
        assert live["counts"]["music"] == 1
