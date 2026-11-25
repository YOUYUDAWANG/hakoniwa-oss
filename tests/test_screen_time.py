"""屏幕时长一处算（后端规范 4，2026-11-15）。

审查读代码确认：同一份屏幕时长算了 5 遍，规则不一样——
- 复盘的总览和节律页把手机实时那一路整包叠在同步那一路上（实时的设备名是 "live"，和同步的不同键），同一小时两份相加；
- 节律页的历史曲线按「设备 + 小时」各算一份再加，又多一份；
- 顶栏信号条只看同步那一路，按天封顶 960 分钟、不按小时封顶 60；
- 观测台只在同步还没到的小时才用实时的。
现在都从 screen_time 取，这里看同一天各处给的数一样、不是两路相加。"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from hakoniwa import desk_pack, observatory, review_hub, screen_time, sense_distill
from hakoniwa.seal import Sealer

JST = ZoneInfo("Asia/Tokyo")
DAY = date(2026, 11, 14)


def at(h: int, m: int = 0) -> datetime:
    return datetime(2026, 11, 14, h, m, tzinfo=JST)


def test_rules_live_only_where_sync_has_nothing_and_every_device_hour_capped():
    """规则本身（不连库）：同一小时同步那一路有数就用它；已经同步过了的小时没有记录就是没用；每台每小时封顶 60。"""
    lo, hi = at(0), at(0) + timedelta(days=1)
    synced = [
        ({"host": "iphone", "device": "a1", "window_start": at(10).isoformat(), "active_seconds": 1500,
          "apps": [{"app": "微信", "seconds": 1500}]}, at(11)),
        ({"host": "iphone", "device": "a1", "window_start": at(10).isoformat(), "active_seconds": 1800,   # 后到的、合计更大的那条
          "apps": [{"app": "微信", "seconds": 1800}]}, at(11)),
    ]
    live = [{"host": "iphone", "device": "live", "live": True, "window_start": at(h).isoformat(), "active_seconds": s,
             "apps": [{"app": "YouTube", "seconds": s}]} for h, s in ((8, 1200), (10, 2400), (14, 1200))]
    mac = [({"host": "macbook", "window_start": at(15).isoformat(), "active_seconds": 3000, "apps": []}, at(16)),
           ({"host": "macbook", "window_start": at(15).isoformat(), "active_seconds": 3000, "apps": []}, at(16)),   # 重送的同一条
           ({"host": "workstation_4", "window_start": at(15).isoformat(), "active_seconds": 2400, "apps": []}, at(16)),
           ({"host": "macbook", "window_start": at(16).isoformat(), "active_seconds": 9000, "apps": []}, at(17))]   # 坏数：一小时 150 分钟
    mac_h, phone_h = screen_time.combine(mac, synced, live, start=lo, end=hi, tz=JST, synced_until=at(11))
    assert {h.hour: (round(v.minutes), v.source) for h, v in phone_h.items()} == {10: (30, "synced"), 14: (20, "live")}
    # 8 点：同步已经到了 11 点，那一小时同步那一路没有记录就是没用手机，不拿实时的补
    assert {h.hour: v.minutes for h, v in mac_h.items()} == {15: 60.0, 16: 60.0}
    assert mac_h[at(15)].devices == {"macbook": 50.0, "workstation_4": 40.0} and mac_h[at(16)].devices == {"macbook": 60.0}

    # 同步还没到的时候，同一小时只有实时的就用实时的
    _, phone_h = screen_time.combine([], [], live, start=lo, end=hi, tz=JST, synced_until=None)
    assert {h.hour: v.source for h, v in phone_h.items()} == {8: "live", 10: "live", 14: "live"}


async def _put(conn, sealer: Sealer, tag: str, source: str, kind: str, occurred_at: datetime, payload: dict) -> None:
    base = {"source": source, "kind": kind, "title": sealer.seal("屏幕记录"), "occurred_at": occurred_at,
            "payload": sealer.seal(json.dumps(payload, ensure_ascii=False))}
    for r in await conn.fetch(
            """SELECT column_name FROM information_schema.columns
               WHERE table_name='events' AND is_nullable='NO' AND column_default IS NULL AND data_type IN ('text', 'character varying')"""):
        base.setdefault(r["column_name"], tag)
    names = list(base)
    await conn.execute(f"INSERT INTO events({', '.join(names)}) VALUES ({', '.join(f'${i + 1}' for i in range(len(names)))})",
                       *[base[k] for k in names])


@pytest.mark.asyncio(loop_scope="session")
async def test_every_page_gives_the_same_phone_minutes_for_the_same_day(pool, clean, settings, monkeypatch):
    """11-14 这天：10 点同步那一路 30 分钟、实时那一路 40 分钟；14 点只有实时的 20 分钟；15 点电脑 30 分钟。
    数据都在 04:00 以后，0 点切和 4 点切是同一天。手机应是 50 分钟（不是 30 + 40 + 20 = 90，也不是只看同步的 30）。

    改前：观测台 50；复盘总览、节律页 100（8 点的实时也补上了，10 点两路相加封顶 60）；节律页历史曲线 110；
    信号条 60（电脑 30 + 手机只看同步的 30）。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    now = at(20)
    async with pool.acquire() as conn:
        for n, sec in enumerate((1500, 1800)):    # 陆续同步过来，同一小时送了两条
            await _put(conn, sealer, f"t-st-10-{n}", "mac-collector", "screentime", at(11),
                       {"host": "iphone", "device": "a1", "window_start": at(10).isoformat(), "window_end": at(11).isoformat(),
                        "active_seconds": sec, "apps": [{"app": "微信", "bundle": "com.tencent.xin", "seconds": sec}]})
        for n, (app, event, when) in enumerate((
                ("哔哩哔哩", "opened", at(8, 10)), ("哔哩哔哩", "closed", at(8, 30)),     # 同步已经到 11 点：这段不算
                ("YouTube", "opened", at(10, 5)), ("YouTube", "closed", at(10, 45)),     # 和同步那一路同一小时：不相加
                ("哔哩哔哩", "opened", at(14, 0)), ("哔哩哔哩", "closed", at(14, 20)))):  # 同步还没到：用实时的
            await _put(conn, sealer, f"t-sw-{n}", "iphone", "app_switch", when, {"app": app, "event": event, "at": when.isoformat()})
        await _put(conn, sealer, "t-aw-15", "mac-collector", "activitywatch", at(16),
                   {"host": "macbook", "window_start": at(15).isoformat(), "active_seconds": 1800, "apps": [{"app": "Cursor", "active_seconds": 1800}]})

        obs = await observatory._build_rhythm_telemetry(conn, sealer, DAY, now)
        rhythm_pack = await desk_pack._rhythm(conn, sealer, DAY, now)  # noqa: SLF001
        daily = await review_hub.build_daily_review(conn, sealer, settings, on_d=DAY, today_d=DAY, now_dt=now)
        rhythm = await review_hub.build_rhythm_review(conn, sealer, settings, on_d=DAY, today_d=DAY, now_dt=now)

    today = obs["phone"]["today"]
    assert today["minutes"] == 50
    assert today["hours"] == [{"hour": 10, "minutes": 30.0, "top_app": "微信"},
                              {"hour": 14, "minutes": 20.0, "top_app": "哔哩哔哩", "live": True}]   # 实时估的小时标出来
    assert sum(h["minutes"] for h in rhythm_pack["phone"]["today"]["active_hours"]) == 50
    assert rhythm_pack["phone"]["today"]["hours"] == round(50 / 60, 1)

    assert daily["kpis"]["phone_screen"]["minutes"] == 50
    assert rhythm["selected_day"]["phone"]["day_usage"]["minutes"] == 50
    assert rhythm["selected_day"]["phone"]["day_usage"]["hours"] == today["hours"]
    day_series = next(x for x in rhythm["history"]["series"] if x["date"] == DAY.isoformat())
    assert day_series["phone_minutes"] == 50 and day_series["mac_minutes"] == 30

    # 信号条：电脑 30 + 手机 50
    for ribbon in (daily["ribbon_14d"], rhythm["ribbon_14d"]):
        assert next(x for x in ribbon if x["date"] == DAY.isoformat())["screen_minutes"] == 80
    assert daily["kpis"]["mac_screen"]["total_minutes"] == 30 and rhythm["selected_day"]["mac"]["total_minutes"] == 30
    assert sum(h["minutes"] for h in obs["hourly_spectrum"]) == 30


@pytest.mark.asyncio(loop_scope="session")
async def test_a_live_span_counts_the_same_however_wide_the_window(pool, clean, settings):
    """实时那一路最后一段没等到关闭、一个多小时后才有下一条：换一个起止去取（节律页 14 天、总览 1 天），这一段算得一样。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        await _put(conn, sealer, "t-sw-a", "iphone", "app_switch", at(3, 0), {"app": "YouTube", "event": "opened", "at": at(3, 0).isoformat()})
        nxt = at(3, 0) + timedelta(hours=3)
        await _put(conn, sealer, "t-sw-b", "iphone", "app_switch", nxt, {"app": "微信", "event": "opened", "at": nxt.isoformat()})
        now = at(20)
        narrow = await screen_time.load(conn, sealer, at(0), at(4), now=now)
        wide = await screen_time.load(conn, sealer, at(0) - timedelta(days=13), at(0) + timedelta(days=1), now=now)
    assert narrow.phone_day(at(0), at(4))["minutes"] == wide.phone_day(at(0), at(4))["minutes"] == 60
