"""手机自己实时报的 App 切换（箱庭手机应用的动作，由快捷指令自动化调用）：
1. 打开和关闭配成一段；没等到关闭就打开了别的，前一段算到那一刻；锁屏结束当前这一段；一段最多算一小时；
2. 还开着的那个算到现在，并单独给出来；太久没有新事件就不再当「实时」；
3. 传进来的是包名时换成名字，手机实报的名字优先；
4. 服务端只留 App、动作、时刻三样，静默归档；手机上的 App 清单只留「包名 → 名字」。"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta

from hakoniwa import events, phone_apps, phone_live

J = phone_live.JST


def t(h: int, m: int = 0, day: int = 12) -> datetime:
    return datetime(2026, 11, day, h, m, tzinfo=J)


def ev(app: str, event: str, when: datetime) -> dict:
    return {"app": app, "event": event, "at": when}


def test_events_pair_into_spans_and_the_open_one_runs_until_now():
    spans, cur = phone_live.intervals([
        ev("微信", "opened", t(21, 50)), ev("微信", "closed", t(22, 10)),
        ev("甲", "opened", t(22, 20)), ev("乙", "opened", t(22, 30)),        # 没等到甲关闭就开了乙
        ev("", "locked", t(22, 40)),                                          # 锁屏：乙到此为止
        ev("别的", "closed", t(22, 45)),                                      # 对不上的关闭不算
        ev("丙", "opened", t(23, 0)),                                          # 还开着
    ], now=t(23, 12))
    assert [(a, s.strftime("%H:%M"), e.strftime("%H:%M")) for a, s, e in spans] == [
        ("微信", "21:50", "22:10"), ("甲", "22:20", "22:30"), ("乙", "22:30", "22:40"), ("丙", "23:00", "23:12")]
    assert cur == {"app": "丙", "since": t(23, 0)}
    hours = {p["window_start"][11:13]: p for p in phone_live.hourly_payloads(spans)}
    assert hours["21"]["active_seconds"] == 600 and hours["23"]["apps"] == [{"app": "丙", "seconds": 720}]
    assert hours["22"]["active_seconds"] == 1800 and all(p["live"] and p["device"] == "live" for p in hours.values())


def test_a_span_without_close_is_capped_and_no_longer_counts_as_open():
    spans, cur = phone_live.intervals([ev("视频", "opened", t(1, 0))], now=t(8, 0))   # 睡前开着，漏了关闭
    assert [(e - s).total_seconds() for _a, s, e in spans] == [] and cur is None        # 超过一小时没下文：不算还开着，也不凭空记时长
    spans, _ = phone_live.intervals([ev("视频", "opened", t(1, 0)), ev("微信", "opened", t(8, 0))], now=t(8, 1))
    assert (spans[0][2] - spans[0][1]).total_seconds() == phone_live.LIVE_MAX_SECONDS   # 等到了下一条：最多算一小时


def test_summarize_resolves_names_and_goes_quiet_when_stale():
    raw = [{"app": "com.cmi.jegotrip", "event": "opened", "at": "2026-11-12T22:00:00+09:00"},
           {"app": "com.cmi.jegotrip", "event": "closed", "at": "2026-11-12T22:05:00+09:00"},
           {"app": "哔哩哔哩", "event": "opened", "at": "2026-11-12T22:06:00+09:00"},
           {"app": "x", "event": "乱写的", "at": "2026-11-12T22:07:00+09:00"}, {"app": "x", "event": "opened", "at": "不是时间"}]
    out = phone_live.summarize(raw, t(22, 30))
    assert out["payloads"][0]["apps"] == [{"app": "哔哩哔哩", "seconds": 1440}, {"app": "无忧行", "seconds": 300}]
    assert out["now"]["app"] == "哔哩哔哩" and out["first"] == t(22, 0) and out["last"] == t(22, 6)
    named = phone_live.summarize(raw, t(22, 30), {"com.cmi.jegotrip": "无忧行（手机上的名字）"})
    assert named["payloads"][0]["apps"][1]["app"] == "无忧行（手机上的名字）"            # 手机实报的名字优先
    assert phone_live.summarize(raw, t(22, 30) + timedelta(hours=40)) is None           # 自动化停了一天半：不再说实时
    assert phone_live.summarize([], t(22, 30)) is None


def test_display_name_prefers_the_phones_own_names():
    item = {"app": "fanear", "bundle": "dev.fandao.fanear"}
    assert phone_apps.display_name(item) == "饭耳"
    assert phone_apps.display_name(item, {"dev.fandao.fanear": "饭耳录音"}) == "饭耳录音"
    assert phone_apps.display_name({"app": "SomeGame", "bundle": "x.y.z"}, {"a.b": "别的"}) == "SomeGame"


def test_server_keeps_only_what_is_needed():
    dirty = {"app": "  微信  ", "event": "opened", "at": "2026-11-12T22:00:00+09:00", "title": "聊天内容不该在这", "url": "https://x"}
    assert events._sanitize_app_switch(dirty) == {"app": "微信", "event": "opened", "at": "2026-11-12T22:00:00+09:00"}
    assert events._sanitize_app_switch({"app": "x", "event": "偷看"})["event"] == ""
    out = asyncio.run(events._iphone_app_switch(None, None, {"payload": dirty}))
    assert (out.status, out.routed_to, out.urgency) == ("routed", "app_switch", "quiet")
    assert asyncio.run(events._iphone_app_switch(None, None, {"payload": {"app": "x", "event": "偷看"}})).status == "ignored"

    apps = events._sanitize_phone_apps({"apps": {"com.tencent.xin": "微信", "": "空的", "a.b": 3, "c.d": "  "}, "device_name": "某人的 iPhone"})
    assert apps == {"apps": {"com.tencent.xin": "微信"}}
    out = asyncio.run(events._mac_collector_phone_apps(None, None, {"payload": {"apps": {"com.tencent.xin": "微信"}}}))
    assert (out.status, out.routed_to, out.urgency) == ("routed", "phone_apps", "quiet")
