"""RFC 5545 日历重复规则统一解析、窗口展开、无损往返与全链路回归测试。"""

from __future__ import annotations

import contextlib
from collections.abc import Iterator
from datetime import date, datetime, time, timedelta, timezone
import time as pytime
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from starlette.testclient import TestClient

from hakoniwa import caldav, calendar_hub, events, gcal, ics_recurrence, mail_safety, mailbox, server
from hakoniwa.seal import Sealer, new_key

JST = ZoneInfo("Asia/Tokyo")
NY = ZoneInfo("America/New_York")
LA = ZoneInfo("America/Los_Angeles")


def _sealer() -> Sealer:
    return Sealer(new_key())


def test_rrule_frequencies_wkst_bysetpos_and_yearly():
    # 1) WKST=SU vs WKST=MO 双周跨周日边界差异
    base_wkst = (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:wkst-1\r\n"
        "DTSTART;TZID=Asia/Tokyo:20261205T100000\r\nDURATION:PT1H\r\n"
        "SUMMARY:周末排练\r\nRRULE:FREQ=WEEKLY;INTERVAL=2;BYDAY=SA,SU;WKST={wkst}\r\n"
        "END:VEVENT\r\nEND:VCALENDAR\r\n"
    )
    win_lo = datetime(2026, 12, 1, tzinfo=JST)
    win_hi = datetime(2026, 12, 25, tzinfo=JST)
    mo_dates = [o.start_at.date().isoformat() for o in ics_recurrence.expand_resource_window(
        ics_recurrence.parse_ics_resource(base_wkst.format(wkst="MO")), win_lo, win_hi, display_tz=JST
    )]
    su_dates = [o.start_at.date().isoformat() for o in ics_recurrence.expand_resource_window(
        ics_recurrence.parse_ics_resource(base_wkst.format(wkst="SU")), win_lo, win_hi, display_tz=JST
    )]
    assert mo_dates == ["2026-12-05", "2026-12-06", "2026-12-19", "2026-12-20"]
    assert su_dates == ["2026-12-05", "2026-12-13", "2026-12-19"]

    # 2) MONTHLY + BYDAY + BYSETPOS（RFC 5545 作用于 period × timeset 全集合）+ BYHOUR/BYMINUTE
    monthly_ics = (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:m-workday\r\n"
        "DTSTART;TZID=Asia/Tokyo:20260130T090000\r\nDTEND;TZID=Asia/Tokyo:20260130T100000\r\n"
        "SUMMARY:月度结算\r\nRRULE:FREQ=MONTHLY;BYDAY=MO,TU,WE,TH,FR;BYSETPOS=-1;BYHOUR=9,17;BYMINUTE=30\r\n"
        "END:VEVENT\r\nEND:VCALENDAR\r\n"
    )
    m_occs = ics_recurrence.expand_resource_window(
        ics_recurrence.parse_ics_resource(monthly_ics),
        datetime(2026, 2, 1, tzinfo=JST),
        datetime(2026, 4, 1, tzinfo=JST),
        display_tz=JST,
    )
    assert [(o.start_at.date().isoformat(), o.start_at.strftime("%H:%M")) for o in m_occs] == [
        ("2026-02-27", "17:30"),
        ("2026-03-31", "17:30"),
    ]
    m_occs_both = ics_recurrence.expand_resource_window(
        ics_recurrence.parse_ics_resource(monthly_ics.replace("BYSETPOS=-1", "BYSETPOS=-2,-1")),
        datetime(2026, 2, 1, tzinfo=JST),
        datetime(2026, 4, 1, tzinfo=JST),
        display_tz=JST,
    )
    assert [(o.start_at.date().isoformat(), o.start_at.strftime("%H:%M")) for o in m_occs_both] == [
        ("2026-02-27", "09:30"),
        ("2026-02-27", "17:30"),
        ("2026-03-31", "09:30"),
        ("2026-03-31", "17:30"),
    ]

    # 3) MONTHLY 负 BYMONTHDAY=-1 + DAILY 负 BYMONTHDAY=-1
    eom_ics = (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:eom-1\r\n"
        "DTSTART;TZID=Asia/Tokyo:20260131T200000\r\nDURATION:PT30M\r\n"
        "SUMMARY:月末记账\r\nRRULE:FREQ=MONTHLY;BYMONTHDAY=-1;COUNT=4\r\n"
        "END:VEVENT\r\nEND:VCALENDAR\r\n"
    )
    eom_occs = ics_recurrence.expand_resource_window(
        ics_recurrence.parse_ics_resource(eom_ics),
        datetime(2026, 1, 1, tzinfo=JST),
        datetime(2026, 6, 1, tzinfo=JST),
        display_tz=JST,
    )
    assert [o.start_at.date().isoformat() for o in eom_occs] == [
        "2026-01-31", "2026-02-28", "2026-03-31", "2026-04-30",
    ]

    # 4) YEARLY 闰日跳过平年 + 全年 BYDAY=1MO
    leap_ics = (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:leap-1\r\n"
        "DTSTART;VALUE=DATE:20240229\r\nSUMMARY:闰日纪念\r\nRRULE:FREQ=YEARLY\r\n"
        "END:VEVENT\r\nEND:VCALENDAR\r\n"
    )
    leap_occs = ics_recurrence.expand_resource_window(
        ics_recurrence.parse_ics_resource(leap_ics),
        datetime(2024, 1, 1, tzinfo=JST),
        datetime(2029, 1, 1, tzinfo=JST),
        display_tz=JST,
    )
    assert [o.start_at.date().isoformat() for o in leap_occs] == ["2024-02-29", "2028-02-29"]


def test_o1_fast_forward_from_2018_to_2026():
    t0 = pytime.perf_counter()
    for freq, extra, expected_min in (
        ("DAILY", "", 7),
        ("WEEKLY", ";BYDAY=MO,WE,FR", 3),
        ("MONTHLY", ";BYMONTHDAY=5", 1),
        ("YEARLY", ";BYMONTH=12;BYMONTHDAY=5", 1),
    ):
        ics = (
            f"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:ff-{freq}\r\n"
            "DTSTART;TZID=Asia/Tokyo:20180101T090000\r\nDTEND;TZID=Asia/Tokyo:20180101T100000\r\n"
            f"SUMMARY:长期日程-{freq}\r\nRRULE:FREQ={freq}{extra}\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
        )
        occs = ics_recurrence.expand_resource_window(
            ics_recurrence.parse_ics_resource(ics),
            datetime(2026, 12, 1, tzinfo=JST),
            datetime(2026, 12, 8, tzinfo=JST),
            display_tz=JST,
        )
        assert len(occs) >= expected_min
    assert (pytime.perf_counter() - t0) < 0.2


def test_dst_spring_gap_fall_fold_custom_vtimezone_and_floating_until():
    # 1) America/New_York 2026-03-08 春跳缺口（02:30 不存在，应顺延至 03:30 EDT）
    spring_ics = (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:dst-spring\r\n"
        "DTSTART;TZID=America/New_York:20260307T023000\r\nDURATION:PT30M\r\n"
        "SUMMARY:深夜巡检\r\nRRULE:FREQ=DAILY;COUNT=3\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
    )
    sp_occs = ics_recurrence.expand_resource_window(
        ics_recurrence.parse_ics_resource(spring_ics),
        datetime(2026, 3, 6, tzinfo=NY),
        datetime(2026, 3, 12, tzinfo=NY),
        display_tz=NY,
    )
    assert [(o.start_at.date().isoformat(), o.start_at.strftime("%H:%M"), o.start_at.utcoffset()) for o in sp_occs] == [
        ("2026-03-07", "02:30", timedelta(hours=-5)),
        ("2026-03-08", "03:30", timedelta(hours=-4)),
        ("2026-03-09", "02:30", timedelta(hours=-4)),
    ]

    # 2) America/New_York 2026-11-01 秋回拨（01:30 锚定 fold=0 -> EDT UTC-4）
    fall_ics = (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:dst-fall\r\n"
        "DTSTART;TZID=America/New_York:20261031T013000\r\nDURATION:PT30M\r\n"
        "SUMMARY:秋回拨任务\r\nRRULE:FREQ=DAILY;COUNT=3\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
    )
    fl_occs = ics_recurrence.expand_resource_window(
        ics_recurrence.parse_ics_resource(fall_ics),
        datetime(2026, 10, 30, tzinfo=NY),
        datetime(2026, 11, 5, tzinfo=NY),
        display_tz=NY,
    )
    assert [(o.start_at.date().isoformat(), o.start_at.utcoffset(), o.start_at.fold) for o in fl_occs] == [
        ("2026-10-31", timedelta(hours=-4), 0),
        ("2026-11-01", timedelta(hours=-4), 0),
        ("2026-11-02", timedelta(hours=-5), 0),
    ]

    # 3) 自定义非 IANA VTIMEZONE（含 STANDARD + DAYLIGHT）
    custom_vtz_ics = "\r\n".join([
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "BEGIN:VTIMEZONE",
        "TZID:X-Custom-East",
        "BEGIN:DAYLIGHT",
        "TZOFFSETFROM:-0500",
        "TZOFFSETTO:-0400",
        "TZNAME:XDT",
        "DTSTART:19700308T020000",
        "RRULE:FREQ=YEARLY;BYMONTH=3;BYDAY=2SU",
        "END:DAYLIGHT",
        "BEGIN:STANDARD",
        "TZOFFSETFROM:-0400",
        "TZOFFSETTO:-0500",
        "TZNAME:XST",
        "DTSTART:19701101T020000",
        "RRULE:FREQ=YEARLY;BYMONTH=11;BYDAY=1SU",
        "END:STANDARD",
        "END:VTIMEZONE",
        "BEGIN:VEVENT",
        "UID:custom-vtz-1",
        "DTSTART;TZID=X-Custom-East:20260307T090000",
        "DURATION:PT1H",
        "SUMMARY:自定义时区晨会",
        "RRULE:FREQ=DAILY;COUNT=3",
        "END:VEVENT",
        "END:VCALENDAR",
    ])
    cv_occs = ics_recurrence.expand_resource_window(
        ics_recurrence.parse_ics_resource(custom_vtz_ics),
        datetime(2026, 3, 6, tzinfo=timezone.utc),
        datetime(2026, 3, 12, tzinfo=timezone.utc),
        display_tz=ZoneInfo("UTC"),
    )
    assert [o.start_at.strftime("%Y-%m-%dT%H:%MZ") for o in cv_occs] == [
        "2026-03-07T14:00Z",  # -0500
        "2026-03-08T13:00Z",  # -0400 (DAYLIGHT生效)
        "2026-03-09T13:00Z",
    ]

    # 4) 浮动 UNTIL（无 Z）必须按事件自身 ev_tz (New_York) 锚定，不得受 display_tz (Asia/Tokyo) 提前截断
    float_until_ics = (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:float-until\r\n"
        "DTSTART;TZID=Eastern Standard Time:20260318T090000\r\nDURATION:PT1H\r\n"
        "SUMMARY:浮动截止测试\r\nRRULE:FREQ=DAILY;UNTIL=20260320T090000\r\n"
        "END:VEVENT\r\nEND:VCALENDAR\r\n"
    )
    fu_occs = ics_recurrence.expand_resource_window(
        ics_recurrence.parse_ics_resource(float_until_ics),
        datetime(2026, 3, 17, tzinfo=JST),
        datetime(2026, 3, 25, tzinfo=JST),
        display_tz=JST,
    )
    # 03-18 09:00 EDT = 03-18 22:00 JST; 03-19 22:00 JST; 03-20 22:00 JST -> 共 3 次
    assert len(fu_occs) == 3
    assert [o.start_at.strftime("%Y-%m-%d %H:%M") for o in fu_occs] == [
        "2026-03-18 22:00",
        "2026-03-19 22:00",
        "2026-03-20 22:00",
    ]


def test_all_day_and_multiday_floating_dates_never_shift_timezone():
    ics = (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:allday-multi\r\n"
        "DTSTART;VALUE=DATE:20261205\r\nDTEND;VALUE=DATE:20261208\r\n"
        "SUMMARY:三天合宿\r\nRRULE:FREQ=WEEKLY;COUNT=2\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
    )
    # 用洛杉矶时区查看仍必须是 12-05..12-08 与 12-12..12-15，绝不因 UTC-8 提前到 12-04
    occs = ics_recurrence.expand_resource_window(
        ics_recurrence.parse_ics_resource(ics, tz_name="Asia/Tokyo"),
        datetime(2026, 12, 1, tzinfo=LA),
        datetime(2026, 12, 20, tzinfo=LA),
        display_tz=LA,
    )
    assert [(o.all_day, o.start_at.date().isoformat(), o.end_at.date().isoformat()) for o in occs] == [
        (True, "2026-12-05", "2026-12-08"),
        (True, "2026-12-12", "2026-12-15"),
    ]


def test_exdate_rdate_and_recurrence_id_overrides_and_cancel():
    ics = "\r\n".join([
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "BEGIN:VEVENT",
        "UID:team-weekly",
        "DTSTART;TZID=Asia/Tokyo:20261201T100000",
        "DTEND;TZID=Asia/Tokyo:20261201T110000",
        "SUMMARY:每周组会",
        "RRULE:FREQ=WEEKLY;COUNT=5",
        "EXDATE;TZID=Asia/Tokyo:20261208T100000",
        "RDATE;TZID=Asia/Tokyo:20261203T150000",
        "END:VEVENT",
        # 第 3 周（12-15）单次改期到 12-16 14:00 并改标题
        "BEGIN:VEVENT",
        "UID:team-weekly",
        "RECURRENCE-ID;TZID=Asia/Tokyo:20261215T100000",
        "DTSTART;TZID=Asia/Tokyo:20261216T140000",
        "DTEND;TZID=Asia/Tokyo:20261216T153000",
        "SUMMARY:每周组会（改期）",
        "LOCATION:大会议室",
        "END:VEVENT",
        # 第 4 周（12-22）用 STATUS:CANCELLED 取消
        "BEGIN:VEVENT",
        "UID:team-weekly",
        "RECURRENCE-ID;TZID=Asia/Tokyo:20261222T100000",
        "DTSTART;TZID=Asia/Tokyo:20261222T100000",
        "DTEND;TZID=Asia/Tokyo:20261222T110000",
        "STATUS:CANCELLED",
        "SUMMARY:每周组会",
        "END:VEVENT",
        "END:VCALENDAR",
    ])
    occs = ics_recurrence.expand_resource_window(
        ics_recurrence.parse_ics_resource(ics),
        datetime(2026, 12, 1, tzinfo=JST),
        datetime(2027, 1, 1, tzinfo=JST),
        display_tz=JST,
    )
    got = [(o.start_at.strftime("%Y-%m-%d %H:%M"), o.title, o.is_override) for o in occs]
    assert got == [
        ("2026-12-01 10:00", "每周组会", False),
        ("2026-12-03 15:00", "每周组会", False),
        ("2026-12-16 14:00", "每周组会（改期）", True),
        ("2026-12-29 10:00", "每周组会", False),
    ]


def test_dos_safety_breakers_and_corrupt_ics_graceful_degrade():
    for bad_freq in ("SECONDLY", "MINUTELY", "HOURLY"):
        ics = (
            f"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:bad-{bad_freq}\r\n"
            "DTSTART;TZID=Asia/Tokyo:20261201T100000\r\nDURATION:PT5M\r\n"
            f"SUMMARY:洪水\r\nRRULE:FREQ={bad_freq}\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
        )
        with pytest.raises(ics_recurrence.RecurrenceSafetyError):
            ics_recurrence.expand_resource_window(
                ics_recurrence.parse_ics_resource(ics),
                datetime(2026, 12, 1, tzinfo=JST),
                datetime(2026, 12, 2, tzinfo=JST),
                display_tz=JST,
            )

    # COUNT 超限 & BYHOUR*BYMINUTE 乘积超限
    huge_cnt_ics = (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:bad-cnt\r\n"
        "DTSTART;TZID=Asia/Tokyo:20261201T100000\r\nDURATION:PT5M\r\n"
        "SUMMARY:超限\r\nRRULE:FREQ=DAILY;COUNT=999999\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
    )
    with pytest.raises(ics_recurrence.RecurrenceSafetyError):
        ics_recurrence.expand_resource_window(
            ics_recurrence.parse_ics_resource(huge_cnt_ics),
            datetime(2026, 12, 1, tzinfo=JST),
            datetime(2026, 12, 5, tzinfo=JST),
            display_tz=JST,
        )

    # 生产窗口展开遇到坏数据 / 恶意 RRULE / 损坏密文必须安全降级回原始 start_at/end_at，严禁 500
    sealer = _sealer()
    rows = [
        {
            "id": "local/hakoniwa/corrupt-1",
            "uid": "corrupt-1",
            "event_id": "corrupt-1",
            "account": "local",
            "source_kind": "caldav",
            "series_id": "",
            "status": "confirmed",
            "summary": sealer.seal("坏 ICS 降级保底"),
            "location": "",
            "description": "",
            "start_at": datetime(2026, 12, 5, 10, 0, tzinfo=JST),
            "end_at": datetime(2026, 12, 5, 11, 0, tzinfo=JST),
            "all_day": False,
            "raw_ics": sealer.seal("BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nRRULE:FREQ=SECONDLY\r\nDTSTART:NOT_A_DATE\r\nEND:VEVENT\r\nEND:VCALENDAR"),
        },
        {
            "id": "local/hakoniwa/malicious-2",
            "uid": "malicious-2",
            "event_id": "malicious-2",
            "account": "local",
            "source_kind": "caldav",
            "series_id": "",
            "status": "confirmed",
            "summary": sealer.seal("高频熔断降级保底"),
            "location": "",
            "description": "",
            "start_at": datetime(2026, 12, 5, 14, 0, tzinfo=JST),
            "end_at": datetime(2026, 12, 5, 15, 0, tzinfo=JST),
            "all_day": False,
            "raw_ics": sealer.seal(huge_cnt_ics),
        },
    ]
    out = ics_recurrence.expand_calendar_rows_in_window(
        rows, sealer, datetime(2026, 12, 5, 0, 0, tzinfo=JST), datetime(2026, 12, 6, 0, 0, tzinfo=JST), tz_name="Asia/Tokyo"
    )
    assert [r["id"] for r in out] == ["local/hakoniwa/corrupt-1", "local/hakoniwa/malicious-2"]
    assert all(r["is_recurring_raw"] is False for r in out)


def test_lossless_caldav_roundtrip_and_scope_patches():
    sealer = _sealer()
    orig_ics = "\r\n".join([
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Apple Inc.//macOS 15//EN",
        "BEGIN:VTIMEZONE",
        "TZID:Asia/Tokyo",
        "BEGIN:STANDARD",
        "TZOFFSETFROM:+0900",
        "TZOFFSETTO:+0900",
        "TZNAME:JST",
        "DTSTART:19700101T000000",
        "END:STANDARD",
        "END:VTIMEZONE",
        "BEGIN:VEVENT",
        "UID:apple-weekly-001",
        "DTSTART;TZID=Asia/Tokyo:20261201T100000",
        "DTEND;TZID=Asia/Tokyo:20261201T110000",
        "SUMMARY:声学实验室例会",
        "LOCATION:63号馆",
        "RRULE:FREQ=WEEKLY;COUNT=5",
        "X-APPLE-TRAVEL-ADVISORY-BEHAVIOR:AUTOMATIC",
        "BEGIN:VALARM",
        "ACTION:DISPLAY",
        "TRIGGER:-PT15M",
        "DESCRIPTION:提醒",
        "END:VALARM",
        "END:VEVENT",
        "END:VCALENDAR",
        "",
    ])
    parsed = caldav.parse_ics_vevent(orig_ics)
    assert parsed["uid"] == "apple-weekly-001"
    assert parsed["title"] == "声学实验室例会"

    # CalDAV render_event_ics 仅改摘要时必须无损保留 RRULE、VALARM、VTIMEZONE、X-APPLE-*
    row = {
        "id": "caldav/default/apple-weekly-001",
        "event_id": "apple-weekly-001",
        "uid": "apple-weekly-001",
        "summary": sealer.seal("声学实验室例会（改名）"),
        "location": sealer.seal("63号馆 504"),
        "description": "",
        "start_at": parsed["start_at"],
        "end_at": parsed["end_at"],
        "all_day": False,
        "status": "confirmed",
        "html_link": "",
        "raw_ics": sealer.seal(orig_ics),
        "created_at": datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc),
        "updated_at": datetime(2026, 12, 1, 1, 0, tzinfo=timezone.utc),
    }
    rendered = caldav.render_event_ics(row, sealer)
    assert "SUMMARY:声学实验室例会（改名）" in rendered
    assert "RRULE:FREQ=WEEKLY;COUNT=5" in rendered
    assert "BEGIN:VALARM" in rendered and "TRIGGER:-PT15M" in rendered
    assert "X-APPLE-TRAVEL-ADVISORY-BEHAVIOR:AUTOMATIC" in rendered
    assert "BEGIN:VTIMEZONE" in rendered

    # 1) scope='one' 修改第 2 次（12-08）到 12-09 14:00
    occ2 = datetime(2026, 12, 8, 10, 0, tzinfo=JST)
    ics_one = ics_recurrence.upsert_ics_override(
        orig_ics, occ2,
        title="声学例会（单次改期）",
        start_at=datetime(2026, 12, 9, 14, 0, tzinfo=JST),
        end_at=datetime(2026, 12, 9, 15, 30, tzinfo=JST),
        all_day=False, location="Zoom",
    )
    occs_one = ics_recurrence.expand_resource_window(
        ics_recurrence.parse_ics_resource(ics_one),
        datetime(2026, 12, 1, tzinfo=JST), datetime(2027, 1, 1, tzinfo=JST), display_tz=JST,
    )
    assert [(o.start_at.strftime("%Y-%m-%d %H:%M"), o.title) for o in occs_one] == [
        ("2026-12-01 10:00", "声学实验室例会"),
        ("2026-12-09 14:00", "声学例会（单次改期）"),
        ("2026-12-15 10:00", "声学实验室例会"),
        ("2026-12-22 10:00", "声学实验室例会"),
        ("2026-12-29 10:00", "声学实验室例会"),
    ]

    # 2) scope='one' 删除刚才改期过的第 2 次：追加 EXDATE 且清理同实例 override
    ics_del_one = ics_recurrence.add_ics_exdate(ics_one, occ2)
    occs_del_one = ics_recurrence.expand_resource_window(
        ics_recurrence.parse_ics_resource(ics_del_one),
        datetime(2026, 12, 1, tzinfo=JST), datetime(2027, 1, 1, tzinfo=JST), display_tz=JST,
    )
    assert [o.start_at.date().isoformat() for o in occs_del_one] == [
        "2026-12-01", "2026-12-15", "2026-12-22", "2026-12-29",
    ]

    # 3) scope='following' 从第 3 次（12-15）拆分并改标题与时间（原 COUNT=5 -> 前段 2 次，新段剩余 COUNT=3）
    occ3 = datetime(2026, 12, 15, 10, 0, tzinfo=JST)
    old_cut, new_series = ics_recurrence.truncate_ics_following(
        orig_ics, occ3,
        new_event={
            "uid": "apple-weekly-002",
            "title": "声学实验室例会（新版）",
            "start_at": datetime(2026, 12, 15, 15, 0, tzinfo=JST),
            "end_at": datetime(2026, 12, 15, 16, 0, tzinfo=JST),
            "all_day": False,
        },
    )
    assert old_cut is not None and new_series is not None
    old_occs = ics_recurrence.expand_resource_window(
        ics_recurrence.parse_ics_resource(old_cut),
        datetime(2026, 12, 1, tzinfo=JST), datetime(2027, 1, 1, tzinfo=JST), display_tz=JST,
    )
    new_occs = ics_recurrence.expand_resource_window(
        ics_recurrence.parse_ics_resource(new_series),
        datetime(2026, 12, 1, tzinfo=JST), datetime(2027, 1, 1, tzinfo=JST), display_tz=JST,
    )
    assert [o.start_at.strftime("%Y-%m-%d %H:%M") for o in old_occs] == ["2026-12-01 10:00", "2026-12-08 10:00"]
    assert [(o.start_at.strftime("%Y-%m-%d %H:%M"), o.title) for o in new_occs] == [
        ("2026-12-15 15:00", "声学实验室例会（新版）"),
        ("2026-12-22 15:00", "声学实验室例会（新版）"),
        ("2026-12-29 15:00", "声学实验室例会（新版）"),
    ]
    assert "BEGIN:VALARM" in new_series

    # 从第 1 次起截断返回 old_cut=None
    old_none, _ = ics_recurrence.truncate_ics_following(orig_ics, datetime(2026, 12, 1, 10, 0, tzinfo=JST), new_event=None)
    assert old_none is None


def test_anti_double_expansion_for_gcal_and_series_id():
    sealer = _sealer()
    rrule_ics = (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:dup-guard\r\n"
        "DTSTART;TZID=Asia/Tokyo:20261201T100000\r\nDTEND;TZID=Asia/Tokyo:20261201T110000\r\n"
        "SUMMARY:防重放日程\r\nRRULE:FREQ=DAILY;COUNT=10\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
    )
    sealed = sealer.seal(rrule_ics)
    rows = [
        # 1) 箱庭已用 series_id 拆成多行的事件：绝不再按 raw_ics 展开
        {
            "id": "local/hakoniwa/s1", "uid": "s1", "event_id": "s1", "account": "local",
            "source_kind": "local", "series_id": "ser_abc", "series_rule": "daily", "status": "confirmed",
            "summary": sealer.seal("连串第1天"), "location": "", "description": "",
            "start_at": datetime(2026, 12, 1, 10, 0, tzinfo=JST), "end_at": datetime(2026, 12, 1, 11, 0, tzinfo=JST),
            "all_day": False, "raw_ics": sealed,
        },
        # 2) Google singleEvents=true 拉回来的行：绝不再按 raw_ics 展开
        {
            "id": "me@example.com/primary/g1", "uid": "g1", "event_id": "g1", "account": "me@example.com",
            "source_kind": "gcal", "series_id": "", "series_rule": "", "status": "confirmed",
            "summary": sealer.seal("谷歌单实例"), "location": "", "description": "",
            "start_at": datetime(2026, 12, 2, 10, 0, tzinfo=JST), "end_at": datetime(2026, 12, 2, 11, 0, tzinfo=JST),
            "all_day": False, "raw_ics": sealed,
        },
        # 3) CalDAV 周期主事件：正常展开 5 天（12-01..12-05）
        {
            "id": "caldav/default/c1", "uid": "c1", "event_id": "c1", "account": "caldav",
            "source_kind": "caldav", "series_id": "", "series_rule": "", "status": "confirmed",
            "summary": sealer.seal("苹果周期例会"), "location": "", "description": "",
            "start_at": datetime(2026, 12, 1, 10, 0, tzinfo=JST), "end_at": datetime(2026, 12, 1, 11, 0, tzinfo=JST),
            "all_day": False, "raw_ics": sealed,
        },
    ]
    out = ics_recurrence.expand_calendar_rows_in_window(
        rows, sealer, datetime(2026, 12, 1, tzinfo=JST), datetime(2026, 12, 6, tzinfo=JST), tz_name="Asia/Tokyo"
    )
    counts: dict[str, int] = {}
    for item in out:
        counts[item["id"]] = counts.get(item["id"], 0) + 1
    assert counts == {
        "local/hakoniwa/s1": 1,
        "me@example.com/primary/g1": 1,
        "caldav/default/c1": 5,
    }


@pytest.mark.asyncio
async def test_remind_recurring_never_misses_next_week_and_never_duplicates(monkeypatch):
    sealer = _sealer()
    weekly_ics = (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:rem-weekly\r\n"
        "DTSTART;TZID=Asia/Tokyo:20261201T100000\r\nDTEND;TZID=Asia/Tokyo:20261201T110000\r\n"
        "SUMMARY:周二早会\r\nLOCATION:Zoom\r\nRRULE:FREQ=WEEKLY;COUNT=4\r\n"
        "END:VEVENT\r\nEND:VCALENDAR\r\n"
    )
    single_row = {
        "id": "local/hakoniwa/single-raw", "uid": "single-raw", "event_id": "single-raw",
        "account": "local", "source_kind": "local", "series_id": "", "status": "confirmed",
        "summary": sealer.seal("单次体检"), "location": "", "description": "", "html_link": "",
        "start_at": datetime(2026, 12, 8, 10, 10, tzinfo=JST),
        "end_at": datetime(2026, 12, 8, 11, 0, tzinfo=JST),
        "all_day": False, "reminded_at": None,
        "raw_ics": sealer.seal("BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:single-raw\r\nDTSTART;TZID=Asia/Tokyo:20261208T101000\r\nEND:VEVENT\r\nEND:VCALENDAR"),
    }
    rec_row = {
        "id": "caldav/default/rem-weekly", "uid": "rem-weekly", "event_id": "rem-weekly",
        "account": "caldav", "source_kind": "caldav", "series_id": "", "status": "confirmed",
        "summary": sealer.seal("周二早会"), "location": sealer.seal("Zoom"), "description": "", "html_link": "",
        "start_at": datetime(2026, 12, 1, 10, 0, tzinfo=JST),
        "end_at": datetime(2026, 12, 1, 11, 0, tzinfo=JST),
        "all_day": False, "reminded_at": None,
        "raw_ics": sealer.seal(weekly_ics),
    }

    class _FakeConn:
        """只实现 remind() 用到的方法。fetch 按真实 SQL 的语义过滤（时间窗、非全天、未提醒过），
        这样 SQL 条件写错时测试会红，而不是像以前那样把参数丢掉、什么行都返回。"""

        session_tz = "Asia/Tokyo"

        def __init__(self) -> None:
            self.rows = [rec_row, single_row]
            self.updated_reminded: list[str] = []
            self.seen_sql: list[str] = []

        async def fetchval(self, sql: str, *args: Any) -> str:
            assert "timezone" in sql.lower()
            return self.session_tz

        async def fetch(self, sql: str, *args: Any) -> list[dict[str, Any]]:
            self.seen_sql.append(sql)
            win_lo, win_hi = args
            out = []
            for r in self.rows:
                if r.get("status") == "cancelled" or r.get("all_day") or r.get("reminded_at") is not None:
                    continue
                soon = win_lo < r["start_at"] <= win_hi
                recurring = bool(r.get("raw_ics")) and r["start_at"] <= win_hi and not r["series_id"] and r["source_kind"] != "gcal"
                if soon or recurring:
                    out.append(r)
            return out

        async def execute(self, sql: str, *args: Any) -> None:
            if "SET reminded_at=now()" in sql:
                rid = args[0]
                self.updated_reminded.append(rid)
                for r in self.rows:
                    if r["id"] == rid:
                        r["reminded_at"] = datetime.now(timezone.utc)

    seen_ext: set[tuple[str, str]] = set()
    emitted: list[dict[str, Any]] = []

    async def _fake_ingest(conn, sealer_, **kw):
        del conn, sealer_
        key = (kw["source"], kw["external_id"])
        if key in seen_ext:
            return {"id": 1, "created": False}
        seen_ext.add(key)
        emitted.append(kw)
        return {"id": len(seen_ext), "created": True}

    monkeypatch.setattr(events, "ingest", _fake_ingest)
    conn = _FakeConn()

    # 第 2 周（12-08 09:40 JST）：命中周二早会 + 单次体检 = 2 次
    n1 = await gcal.remind(conn, sealer, datetime(2026, 12, 8, 9, 40, tzinfo=JST))
    assert n1 == 2
    assert conn.updated_reminded == ["local/hakoniwa/single-raw"]
    assert rec_row["reminded_at"] is None  # 周期事件绝不写 reminded_at 静音下周

    # 2 分钟后再次轮询：两者都必须去重，返回 0
    n2 = await gcal.remind(conn, sealer, datetime(2026, 12, 8, 9, 42, tzinfo=JST))
    assert n2 == 0

    # 第 3 周（12-15 09:40 JST）：周二早会再次准时提醒，返回 1
    n3 = await gcal.remind(conn, sealer, datetime(2026, 12, 15, 9, 40, tzinfo=JST))
    assert n3 == 1
    ext_ids = [e["external_id"] for e in emitted if "rem-weekly" in e["external_id"]]
    assert ext_ids == [
        "starting:caldav/default/rem-weekly:2026-12-08T01:00:00Z",
        "starting:caldav/default/rem-weekly:2026-12-15T01:00:00Z",
    ]


@pytest.mark.asyncio
async def test_mailbox_inspect_conflict_with_recurring_and_respond_persists_raw_ics():
    sealer = _sealer()
    recurring_class_ics = (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:class-mon\r\n"
        "DTSTART;TZID=Asia/Tokyo:20261005T140000\r\nDTEND;TZID=Asia/Tokyo:20261005T153000\r\n"
        "SUMMARY:声学基础课\r\nRRULE:FREQ=WEEKLY;BYDAY=MO\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
    )
    invite_ics = (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nMETHOD:REQUEST\r\nBEGIN:VEVENT\r\n"
        "UID:mail-inv-rec-1@example.com\r\n"
        "DTSTART;TZID=Asia/Tokyo:20261207T143000\r\nDTEND;TZID=Asia/Tokyo:20261207T153000\r\n"
        "RRULE:FREQ=WEEKLY;COUNT=3\r\n"
        "SUMMARY:跨组讨论会\r\nLOCATION:https://zoom.us/j/123456\r\n"
        "END:VEVENT\r\nEND:VCALENDAR\r\n"
    )

    class _FakeMailConn:
        def __init__(self) -> None:
            self.executed: list[tuple[str, tuple[Any, ...]]] = []

        async def fetch(self, sql: str, *args: Any) -> list[dict[str, Any]]:
            del sql, args
            return [{
                "id": "caldav/default/class-mon", "uid": "class-mon", "event_id": "class-mon",
                "summary": sealer.seal("声学基础课"),
                "start_at": datetime(2026, 10, 5, 14, 0, tzinfo=JST),
                "end_at": datetime(2026, 10, 5, 15, 30, tzinfo=JST),
                "all_day": False, "source_kind": "caldav", "series_id": "", "status": "confirmed",
                "raw_ics": sealer.seal(recurring_class_ics),
            }]

        async def fetchrow(self, sql: str, *args: Any) -> dict[str, Any] | None:
            if "FROM mail_messages" in sql:
                return {
                    "id": "m1", "account": "me@example.com",
                    "sealed_ics": sealer.seal(invite_ics), "sealed_body": "",
                }
            return None

        async def execute(self, sql: str, *args: Any) -> None:
            self.executed.append((sql, args))

        def transaction(self):
            class _Tx:
                async def __aenter__(self_tx):
                    return None

                async def __aexit__(self_tx, *a: Any) -> bool:
                    return False

            return _Tx()

    conn = _FakeMailConn()
    info = await mailbox.inspect_message_ics(conn, sealer, sealer.seal(invite_ics), account_email="me@example.com")
    assert info is not None
    assert info["conflict_status"] == "conflict"
    assert len(info["conflicts"]) == 1
    assert info["conflicts"][0]["summary"] == "声学基础课"
    assert info["conflicts"][0]["start_at"].startswith("2026-12-07T14:00:00")

    resp = await mailbox.respond_ics(None, conn, sealer, "m1", "accept", send_reply=False)  # type: ignore[arg-type]
    assert resp["ok"] is True
    assert len(conn.executed) == 1
    insert_sql, insert_args = conn.executed[0]
    assert "raw_ics" in insert_sql
    persisted_ics = sealer.open(insert_args[-1])
    assert "RRULE:FREQ=WEEKLY;COUNT=3" in persisted_ics


def test_mail_safety_compat_tz_unknown_and_quotes():
    ics = (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nMETHOD:REQUEST\r\nBEGIN:VEVENT\r\n"
        "UID:unk-tz-1\r\n"
        "DTSTART;TZID=Mars/Olympus_Mons:20261210T100000\r\n"
        "DURATION:PT45M\r\n"
        'ORGANIZER;CN="Doe: Jane":mailto:jane@example.com\r\n'
        "ATTENDEE;CN=Me;PARTSTAT=TENTATIVE:mailto:me@example.com\r\n"
        "END:VEVENT\r\nEND:VCALENDAR\r\n"
    )
    inv = mail_safety.parse_ics_invite(ics, self_email="me@example.com", extra_body="Join https://meet.google.com/xyz-abcd-efg now")
    assert inv is not None
    assert inv["tz_unknown"] is True
    assert inv["title"] == "日程邀请"
    assert inv["organizer_name"] == "Doe: Jane"
    assert inv["rsvp"] == "TENTATIVE"
    assert inv["meeting_link"] == "https://meet.google.com/xyz-abcd-efg"


# ---------------------------------------------------------------------------
# R2 根治回归（Wave 6 异构审查 Grok / Doubao 两份报告的 P0 / P1 / P2 反例）
# ---------------------------------------------------------------------------
_PLAIN_SEALER = type("_PlainSealer", (), {"open": staticmethod(lambda v: v), "seal": staticmethod(lambda v: v)})()


def _vevent(uid: str, rrule: str, extra: str = "", start: str = "20261201T100000", end: str = "20261201T110000") -> str:
    return (
        f"BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nUID:{uid}\r\n"
        f"DTSTART;TZID=Asia/Tokyo:{start}\r\nDTEND;TZID=Asia/Tokyo:{end}\r\nSUMMARY:周会\r\nRRULE:{rrule}\r\n{extra}END:VEVENT\r\nEND:VCALENDAR"
    )


def _view(ics: str, lo: datetime, hi: datetime, tz: tzinfo = JST) -> list[str]:
    return [
        o.start_at.astimezone(tz).strftime("%m-%d %H:%M") + (f"[{o.title}]" if o.is_override else "")
        for o in ics_recurrence.expand_resource_window(ics_recurrence.parse_ics_resource(ics), lo, hi, display_tz=tz)
    ]


def test_r2_large_window_matching_is_never_mistaken_for_empty():
    """P0-5：窗口内实例数超过物化上限时，不能把「窗口里有没有」误判成「没有」。"""
    daily = _vevent("d", "FREQ=DAILY", start="20250101T090000", end="20250101T100000")
    row = {"id": "x", "uid": "x", "start_at": datetime(2025, 1, 1, 9, tzinfo=JST), "end_at": datetime(2025, 1, 1, 10, tzinfo=JST),
           "all_day": False, "raw_ics": daily, "series_id": "", "source_kind": "caldav", "summary": "每日", "location": "", "description": ""}
    utc = timezone.utc
    assert ics_recurrence.row_matches_window(row, _PLAIN_SEALER, datetime(2026, 1, 1, tzinfo=utc), datetime(2027, 7, 1, tzinfo=utc)) is True
    assert ics_recurrence.row_matches_window(row, _PLAIN_SEALER, datetime(2026, 1, 1, tzinfo=utc), datetime(2036, 1, 1, tzinfo=utc)) is True
    assert ics_recurrence.row_matches_window(row, _PLAIN_SEALER, datetime(2026, 1, 1, tzinfo=utc), None) is True
    # COUNT 早已用尽的规则在远后的窗口里确实是「没有」，不能被早停放宽成「有」。
    spent = {**row, "raw_ics": _vevent("d", "FREQ=DAILY;COUNT=10", start="20250101T090000", end="20250101T100000")}
    assert ics_recurrence.row_matches_window(spent, _PLAIN_SEALER, datetime(2026, 1, 1, tzinfo=utc), datetime(2036, 1, 1, tzinfo=utc)) is False
    # 安全熔断原样保留：高频规则、超限 COUNT、超限全量物化仍然拒绝。
    for bad in ("FREQ=SECONDLY", "FREQ=MINUTELY", "FREQ=HOURLY", "FREQ=DAILY;COUNT=999999"):
        with pytest.raises(ics_recurrence.RecurrenceSafetyError):
            ics_recurrence.expand_resource_window(ics_recurrence.parse_ics_resource(_vevent("b", bad)), datetime(2026, 1, 1, tzinfo=utc), datetime(2026, 1, 3, tzinfo=utc), display_tz=JST)
    with pytest.raises(ics_recurrence.RecurrenceSafetyError):
        ics_recurrence.expand_resource_window(ics_recurrence.parse_ics_resource(daily), datetime(2026, 1, 1, tzinfo=utc), datetime(2036, 1, 1, tzinfo=utc), display_tz=JST)


def test_r2_stop_after_returns_the_same_prefix_as_a_full_expansion():
    daily = _vevent("d", "FREQ=DAILY", start="20250101T090000", end="20250101T100000")
    lo, hi = datetime(2026, 1, 1, tzinfo=timezone.utc), datetime(2027, 7, 1, tzinfo=timezone.utc)
    res = ics_recurrence.parse_ics_resource(daily)
    full = ics_recurrence.expand_resource_window(res, lo, hi, display_tz=JST)
    # 18 个月 = 546 天；09:00 JST = 00:00Z，半开区间不含 2027-07-01 那一场。
    assert len(full) == 546
    for n in (1, 3, 50):
        assert ics_recurrence.expand_resource_window(res, lo, hi, display_tz=JST, stop_after=n) == full[:n]
    # 默认物化上限从 500 提到 2000：18 个月的每日重复（546 场）可以完整物化，不再熔断降级。
    assert ics_recurrence.MAX_OCCURRENCES >= 2000


def test_r2_exdate_value_date_excludes_a_timed_occurrence():
    """P1-1：定时事件上的 EXDATE;VALUE=DATE 要按主事件时区下的本地日期排除，不能当成午夜的瞬间去比。"""
    lo, hi = datetime(2026, 12, 1, tzinfo=JST), datetime(2026, 12, 10, tzinfo=JST)
    only_date = _vevent("e", "FREQ=DAILY;COUNT=3", "EXDATE;VALUE=DATE:20261202\r\n")
    assert _view(only_date, lo, hi) == ["12-01 10:00", "12-03 10:00"]
    mixed = _vevent("e", "FREQ=DAILY;COUNT=4", "EXDATE;VALUE=DATE:20261202\r\nEXDATE;TZID=Asia/Tokyo:20261203T100000\r\n")
    assert _view(mixed, lo, hi) == ["12-01 10:00", "12-04 10:00"]
    # 只排除那一天，不影响其他天的同一时刻。
    other_day = _vevent("e", "FREQ=DAILY;COUNT=3", "EXDATE;VALUE=DATE:20261205\r\n")
    assert _view(other_day, lo, hi) == ["12-01 10:00", "12-02 10:00", "12-03 10:00"]


def test_r2_byweekno_and_byyearday_expand_exactly_and_unknown_by_keys_raise():
    """P1-2：BYWEEKNO / BYYEARDAY 按 RFC 5545 精确展开；不认识的 BY* 显式报错，绝不静默换成另一套日期。"""
    utc = timezone.utc
    lo, hi = datetime(2026, 1, 1, tzinfo=utc), datetime(2027, 4, 1, tzinfo=utc)

    def dates(rrule: str) -> list[str]:
        ics = f"BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nUID:y\r\nDTSTART;VALUE=DATE:20260101\r\nSUMMARY:Y\r\nRRULE:{rrule}\r\nEND:VEVENT\r\nEND:VCALENDAR"
        return [o.start_at.date().isoformat() for o in ics_recurrence.expand_resource_window(ics_recurrence.parse_ics_resource(ics), lo, hi, display_tz=ZoneInfo("UTC"))]

    assert dates("FREQ=YEARLY;BYYEARDAY=100")[1:] == ["2026-04-10"]
    assert dates("FREQ=YEARLY;BYYEARDAY=-1")[1:] == ["2026-12-31"]
    assert dates("FREQ=YEARLY;BYYEARDAY=1,60,120")[:4] == ["2026-01-01", "2026-03-01", "2026-04-30", "2027-01-01"]
    assert dates("FREQ=YEARLY;BYWEEKNO=20;BYDAY=MO")[1:] == ["2026-05-11"]
    assert dates("FREQ=YEARLY;BYWEEKNO=20")[1:] == [f"2026-05-{d:02d}" for d in range(11, 18)]
    assert dates("FREQ=YEARLY;BYWEEKNO=-1;BYDAY=MO")[1:] == ["2026-12-28"]
    # 2026 年（WKST=MO）有 53 周，第 53 周跨年延伸到 2027-01-03。
    assert dates("FREQ=YEARLY;BYWEEKNO=53")[1:] == ["2026-12-28", "2026-12-29", "2026-12-30", "2026-12-31", "2027-01-01", "2027-01-02", "2027-01-03"]
    for bad in ("FREQ=DAILY;BYFOO=1", "FREQ=YEARLY;BYWEEKNO=20;BYSECOND=0;BYNOEVER=3"):
        with pytest.raises(ics_recurrence.RecurrenceSafetyError):
            dates(bad)


def test_r2_dtstart_is_always_the_first_instance():
    """P1-9（RFC 5545 §203.0.113.1）：DTSTART 不匹配 BYDAY / BYMONTHDAY 时仍是第一个实例。"""
    lo, hi = datetime(2026, 12, 1, tzinfo=JST), datetime(2027, 3, 1, tzinfo=JST)
    # 2026-12-02 是周三
    assert _view(_vevent("w", "FREQ=WEEKLY;BYDAY=MO;COUNT=3", start="20261202T160000", end="20261202T170000"), lo, hi) == [
        "12-02 16:00", "12-07 16:00", "12-14 16:00",
    ]
    assert _view(_vevent("w", "FREQ=MONTHLY;BYMONTHDAY=15;COUNT=3", start="20261220T160000", end="20261220T170000"), lo, hi) == [
        "12-20 16:00", "01-15 16:00", "02-15 16:00",
    ]
    # DTSTART 本来就匹配规则时不能重复发两次。
    assert _view(_vevent("w", "FREQ=WEEKLY;BYDAY=WE;COUNT=3", start="20261202T160000", end="20261202T170000"), lo, hi) == [
        "12-02 16:00", "12-09 16:00", "12-16 16:00",
    ]
    # UNTIL 早于 DTSTART 时首实例被排除，序列为空。
    assert _view(_vevent("w", "FREQ=DAILY;UNTIL=20261201T000000Z"), lo, hi) == []


def test_r2_rdate_period_keeps_its_own_duration():
    """P2-2：RDATE;VALUE=PERIOD 自带时长（start/duration 与 start/end 两种写法），不被主事件时长截断。"""
    lo, hi = datetime(2026, 12, 1, tzinfo=JST), datetime(2026, 12, 10, tzinfo=JST)
    ics = _vevent("p", "FREQ=DAILY;COUNT=2", "RDATE;VALUE=PERIOD:20261203T150000/PT2H,20261204T150000/20261204T163000\r\n")
    got = [(o.start_at.astimezone(JST).strftime("%m-%d %H:%M"), o.end_at.astimezone(JST).strftime("%H:%M")) for o in ics_recurrence.expand_resource_window(ics_recurrence.parse_ics_resource(ics), lo, hi, display_tz=JST)]
    assert got == [("12-01 10:00", "11:00"), ("12-02 10:00", "11:00"), ("12-03 15:00", "17:00"), ("12-04 15:00", "16:30")]


def test_r2_custom_vtimezone_holds_last_offset_and_never_applies_a_future_transition():
    """P1-3：没有 RRULE 的 VTIMEZONE 偏移要跨年保持；目标早于一切过渡时用 TZOFFSETFROM。"""
    def zone(*observances: str) -> tzinfo:
        lines = ["BEGIN:VTIMEZONE", "TZID:T"]
        for block in observances:
            lines += ["BEGIN:" + block.split("|")[0], *block.split("|")[1:], "END:" + block.split("|")[0]]
        return ics_recurrence.parse_vtimezone_block([*lines, "END:VTIMEZONE"])[1]

    # 1970 年定下的标准时间 / 夏令时，都没有 RRULE：最后一次生效的是 1970-03-01 的夏令时，之后一直保持 +10:00。
    historical = zone(
        "STANDARD|TZOFFSETFROM:+1000|TZOFFSETTO:+0900|TZNAME:XST|DTSTART:19700101T000000",
        "DAYLIGHT|TZOFFSETFROM:+0900|TZOFFSETTO:+1000|TZNAME:XDT|DTSTART:19700301T000000",
    )
    at = lambda z, text: datetime.strptime(text, "%Y-%m-%d %H:%M").replace(tzinfo=z)
    assert at(historical, "1970-02-15 09:00").utcoffset() == timedelta(hours=9)
    assert at(historical, "1970-05-01 09:00").utcoffset() == timedelta(hours=10)
    assert at(historical, "2026-06-15 09:00").utcoffset() == timedelta(hours=10)
    assert at(historical, "2026-01-15 09:00").utcoffset() == timedelta(hours=10)

    # 带 RRULE 的美东式时区：第一次夏令时（1970-03-08）之前仍是标准时间 -05:00。
    eastern = zone(
        "DAYLIGHT|TZOFFSETFROM:-0500|TZOFFSETTO:-0400|TZNAME:XDT|DTSTART:19700308T020000|RRULE:FREQ=YEARLY;BYMONTH=3;BYDAY=2SU",
        "STANDARD|TZOFFSETFROM:-0400|TZOFFSETTO:-0500|TZNAME:XST|DTSTART:19701101T020000|RRULE:FREQ=YEARLY;BYMONTH=11;BYDAY=1SU",
    )
    assert at(eastern, "1970-02-15 09:00").utcoffset() == timedelta(hours=-5)
    assert at(eastern, "1970-02-15 09:00").tzname() == "XST"
    assert at(eastern, "2026-07-01 09:00").utcoffset() == timedelta(hours=-4)
    assert at(eastern, "2026-12-15 09:00").utcoffset() == timedelta(hours=-5)

    # RDATE 让同一个偏移在不同年代重新生效：三个纪元的偏移各归各位。
    eras = ics_recurrence.parse_vtimezone_block([
        "BEGIN:VTIMEZONE", "TZID:E",
        "BEGIN:STANDARD", "TZOFFSETFROM:+0800", "TZOFFSETTO:+0900", "TZNAME:NINE", "DTSTART:19700101T000000", "RDATE:20110101T000000", "END:STANDARD",
        "BEGIN:STANDARD", "TZOFFSETFROM:+0900", "TZOFFSETTO:+0930", "TZNAME:NINEHALF", "DTSTART:19900101T000000", "END:STANDARD",
        "BEGIN:STANDARD", "TZOFFSETFROM:+0930", "TZOFFSETTO:+0800", "TZNAME:EIGHT", "DTSTART:20000101T000000", "END:STANDARD",
        "END:VTIMEZONE",
    ])[1]
    assert [at(eras, t).utcoffset() for t in ("1985-06-01 09:00", "1995-06-01 09:00", "2005-06-01 09:00", "2026-06-01 09:00")] == [
        timedelta(hours=9), timedelta(minutes=570), timedelta(hours=8), timedelta(hours=9),
    ]
    assert at(eras, "1969-06-01 09:00").utcoffset() == timedelta(hours=8)  # 首过渡之前是 TZOFFSETFROM


def test_r2_custom_vtimezone_spring_gap_is_shifted_forward_like_iana():
    """P1-3 / P2-1：自定义时区春跳缺口里的壁钟（02:00->03:00 之间的 02:30）按 IANA 的做法顺延成 03:30。"""
    ics = "\r\n".join([
        "BEGIN:VCALENDAR",
        "BEGIN:VTIMEZONE", "TZID:X-Custom-East",
        "BEGIN:DAYLIGHT", "TZOFFSETFROM:-0500", "TZOFFSETTO:-0400", "TZNAME:XDT", "DTSTART:19700308T020000", "RRULE:FREQ=YEARLY;BYMONTH=3;BYDAY=2SU", "END:DAYLIGHT",
        "BEGIN:STANDARD", "TZOFFSETFROM:-0400", "TZOFFSETTO:-0500", "TZNAME:XST", "DTSTART:19701101T020000", "RRULE:FREQ=YEARLY;BYMONTH=11;BYDAY=1SU", "END:STANDARD",
        "END:VTIMEZONE",
        "BEGIN:VEVENT", "UID:gap", "DTSTART;TZID=X-Custom-East:20260307T023000", "DURATION:PT30M", "SUMMARY:深夜巡检", "RRULE:FREQ=DAILY;COUNT=3", "END:VEVENT",
        "END:VCALENDAR",
    ])
    custom = ics_recurrence.parse_vtimezone_block(ics.split("BEGIN:VTIMEZONE")[1].split("END:VTIMEZONE")[0].join(["BEGIN:VTIMEZONE", "END:VTIMEZONE"]).split("\r\n"))[1]
    iana = ZoneInfo("America/New_York")
    gap = datetime(2026, 3, 8, 2, 30)
    got = ics_recurrence.combine_wall_time(gap.date(), gap.time(), custom)
    want = ics_recurrence.combine_wall_time(gap.date(), gap.time(), iana)
    assert got.astimezone(timezone.utc) == want.astimezone(timezone.utc) == datetime(2026, 3, 8, 7, 30, tzinfo=timezone.utc)
    assert got.replace(tzinfo=None) == want.replace(tzinfo=None) == datetime(2026, 3, 8, 3, 30)
    # 秋回拨：01:30 出现两遍，锚定夏令时那一遍（fold=0）。
    fold = datetime(2026, 11, 1, 1, 30)
    assert ics_recurrence.combine_wall_time(fold.date(), fold.time(), custom).astimezone(timezone.utc) == ics_recurrence.combine_wall_time(fold.date(), fold.time(), iana).astimezone(timezone.utc)
    # 展开到显示时区后的壁钟也和 IANA 路径一致，不会显示成缺口里不存在的 02:30。
    occs = ics_recurrence.expand_resource_window(ics_recurrence.parse_ics_resource(ics), datetime(2026, 3, 6, tzinfo=timezone.utc), datetime(2026, 3, 12, tzinfo=timezone.utc), display_tz=iana)
    assert [(o.start_at.date().isoformat(), o.start_at.strftime("%H:%M %Z")) for o in occs] == [
        ("2026-03-07", "02:30 EST"), ("2026-03-08", "03:30 EDT"), ("2026-03-09", "02:30 EDT"),
    ]


def test_r2_custom_vtimezone_matches_iana_all_year_round():
    """自定义 VTIMEZONE 与 IANA America/New_York 在全年逐点一致（两个换算方向），含春跳缺口与秋回拨的两遍。"""
    vtz = (
        "BEGIN:VTIMEZONE\r\nTZID:X-Custom-East\r\n"
        "BEGIN:DAYLIGHT\r\nTZOFFSETFROM:-0500\r\nTZOFFSETTO:-0400\r\nTZNAME:XDT\r\nDTSTART:19700308T020000\r\nRRULE:FREQ=YEARLY;BYMONTH=3;BYDAY=2SU\r\nEND:DAYLIGHT\r\n"
        "BEGIN:STANDARD\r\nTZOFFSETFROM:-0400\r\nTZOFFSETTO:-0500\r\nTZNAME:XST\r\nDTSTART:19701101T020000\r\nRRULE:FREQ=YEARLY;BYMONTH=11;BYDAY=1SU\r\nEND:STANDARD\r\n"
        "END:VTIMEZONE"
    )
    custom = ics_recurrence.parse_vtimezone_block(vtz.split("\r\n"))[1]
    iana = ZoneInfo("America/New_York")
    names = {"EDT": "XDT", "EST": "XST"}

    t = datetime(2026, 1, 1)
    while t < datetime(2027, 1, 1):
        c = t.replace(tzinfo=timezone.utc).astimezone(custom)
        i = t.replace(tzinfo=timezone.utc).astimezone(iana)
        assert (c.replace(tzinfo=None), c.tzname()) == (i.replace(tzinfo=None), names.get(i.tzname(), i.tzname())), t
        c = ics_recurrence.combine_wall_time(t.date(), t.time(), custom)
        i = ics_recurrence.combine_wall_time(t.date(), t.time(), iana)
        assert (c.astimezone(timezone.utc), c.replace(tzinfo=None)) == (i.astimezone(timezone.utc), i.replace(tzinfo=None)), t
        t += timedelta(hours=1)


def test_r2_week_numbers_follow_iso_for_wkst_mo():
    """BYWEEKNO 的周编号基础：与 ISO 日历逐日一致（WKST=MO），长年份有 53 周。"""
    for year in (2020, 2026):
        assert ics_recurrence._weeks_in_year(year, 0) == 53
    for year in (2021, 2025):
        assert ics_recurrence._weeks_in_year(year, 0) == 52
    day = date(2026, 1, 1)
    while day.year == 2026:
        assert ics_recurrence._week_year(day, 0) == day.isocalendar()[:2]
        day += timedelta(days=1)


def test_r2_scope_all_shift_moves_exdates_and_recurrence_ids_with_the_series():
    """P0-1：scope=all 整串平移时，EXDATE 与已有例外的 RECURRENCE-ID 按同一平移量重设基准，不会同一天双场，也不会让被排除的那场复活。"""
    series = "\r\n".join([
        "BEGIN:VCALENDAR",
        "BEGIN:VEVENT", "UID:t", "DTSTART;TZID=Asia/Tokyo:20261201T100000", "DTEND;TZID=Asia/Tokyo:20261201T110000", "SUMMARY:周会",
        "RRULE:FREQ=WEEKLY;BYDAY=TU;COUNT=4", "EXDATE;TZID=Asia/Tokyo:20261215T100000", "END:VEVENT",
        # 原本 12-08 那一场被改到 12-09 14:00
        "BEGIN:VEVENT", "UID:t", "RECURRENCE-ID;TZID=Asia/Tokyo:20261208T100000",
        "DTSTART;TZID=Asia/Tokyo:20261209T140000", "DTEND;TZID=Asia/Tokyo:20261209T150000", "SUMMARY:周会 moved", "END:VEVENT",
        "END:VCALENDAR",
    ])
    lo, hi = datetime(2026, 11, 25, tzinfo=JST), datetime(2027, 1, 10, tzinfo=JST)
    assert _view(series, lo, hi) == ["12-01 10:00", "12-09 14:00[周会 moved]", "12-22 10:00"]

    shifted = ics_recurrence.patch_ics_master(
        series, start_at=datetime(2026, 12, 2, 10, 0, tzinfo=JST), end_at=datetime(2026, 12, 2, 11, 0, tzinfo=JST),
    )
    lines = shifted.split("\r\n")
    assert "RRULE:FREQ=WEEKLY;BYDAY=WE;COUNT=4" in lines      # 单一 BYDAY 跟着从周二改成周三
    assert "EXDATE;TZID=Asia/Tokyo:20261216T100000" in lines   # 原来排除的那场跟着挪到 12-16
    assert "RECURRENCE-ID;TZID=Asia/Tokyo:20261209T100000" in lines  # 例外块钉住新串的 12-09 那一场
    assert "DTSTART;TZID=Asia/Tokyo:20261209T140000" in lines  # 例外自己的时间保留
    # 新串是 12-02 / 09 / 16 / 23 四场：09 被例外替换、16 被排除，没有双场也没有复活。
    assert _view(shifted, lo, hi) == ["12-02 10:00", "12-09 14:00[周会 moved]", "12-23 10:00"]

    # 关键不变量：start_at 与原 DTSTART 是同一瞬间时平移量为 0，EXDATE / RECURRENCE-ID 一个字节都不动。
    untouched = ics_recurrence.patch_ics_master(series, title="只改名", start_at=datetime(2026, 12, 1, 10, 0, tzinfo=JST), end_at=datetime(2026, 12, 1, 11, 0, tzinfo=JST))
    assert [ln for ln in untouched.split("\r\n") if ln.startswith(("RRULE", "EXDATE", "RECURRENCE-ID"))] == [
        ln for ln in series.split("\r\n") if ln.startswith(("RRULE", "EXDATE", "RECURRENCE-ID"))
    ]


def test_r2_scope_all_shift_keeps_month_day_rule_and_leaves_multi_value_rules_alone():
    """P0-1 / Doubao P2-1：月日规则整串换日期时同步改写 BYMONTHDAY；多值或带序号的规则描述的是模式，不被改写。"""
    monthly = _vevent("m", "FREQ=MONTHLY;BYMONTHDAY=15;COUNT=3", start="20261215T100000", end="20261215T110000")
    moved = ics_recurrence.patch_ics_master(monthly, start_at=datetime(2026, 12, 20, 10, 0, tzinfo=JST), end_at=datetime(2026, 12, 20, 11, 0, tzinfo=JST))
    assert "RRULE:FREQ=MONTHLY;BYMONTHDAY=20;COUNT=3" in moved.split("\r\n")
    assert _view(moved, datetime(2026, 12, 1, tzinfo=JST), datetime(2027, 3, 1, tzinfo=JST)) == ["12-20 10:00", "01-20 10:00", "02-20 10:00"]

    multi = _vevent("m", "FREQ=MONTHLY;BYMONTHDAY=10,20,30;COUNT=3", start="20261210T100000", end="20261210T110000")
    kept = ics_recurrence.patch_ics_master(multi, start_at=datetime(2026, 12, 12, 10, 0, tzinfo=JST), end_at=datetime(2026, 12, 12, 11, 0, tzinfo=JST))
    assert "RRULE:FREQ=MONTHLY;BYMONTHDAY=10,20,30;COUNT=3" in kept.split("\r\n")
    ordinal = _vevent("m", "FREQ=MONTHLY;BYDAY=2TU;COUNT=3", start="20261208T100000", end="20261208T110000")
    assert "RRULE:FREQ=MONTHLY;BYDAY=2TU;COUNT=3" in ics_recurrence.patch_ics_master(
        ordinal, start_at=datetime(2026, 12, 9, 10, 0, tzinfo=JST), end_at=datetime(2026, 12, 9, 11, 0, tzinfo=JST),
    ).split("\r\n")


def test_r2_session_timezone_never_rewrites_a_new_york_wall_clock():
    """P0-3：库里的 start_at 按连接会话时区（Asia/Tokyo）读出，回写 raw_ics 时不能把 America/New_York 的 09:00 改成东京壁钟。"""
    ny_ics = (
        "BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nUID:ny\r\nDTSTART;TZID=America/New_York:20260318T090000\r\n"
        "DTEND;TZID=America/New_York:20260318T100000\r\nSUMMARY:NY weekly\r\nRRULE:FREQ=WEEKLY\r\nEND:VEVENT\r\nEND:VCALENDAR"
    )
    sealer = _sealer()
    parsed = caldav.parse_ics_vevent(ny_ics)
    # asyncpg 读回的 timestamptz 带 Asia/Tokyo（db.py 建池时按 settings.timezone 设的会话时区）。
    row_start = parsed["start_at"].astimezone(JST)
    row = {
        "id": "caldav/default/ny", "event_id": "ny", "uid": "ny",
        "summary": sealer.seal("NY weekly"), "location": "", "description": "",
        "start_at": row_start, "end_at": parsed["end_at"].astimezone(JST), "all_day": False, "status": "confirmed", "html_link": "",
        "raw_ics": sealer.seal(ny_ics),
        "created_at": datetime(2026, 3, 1, tzinfo=timezone.utc), "updated_at": datetime(2026, 3, 1, tzinfo=timezone.utc),
    }
    rendered = caldav.render_event_ics(row, sealer)
    assert "DTSTART;TZID=America/New_York:20260318T090000" in rendered.split("\r\n")
    assert "DTEND;TZID=America/New_York:20260318T100000" in rendered.split("\r\n")
    # 夏令时结束后的 11-04 仍是东部时间 09:00（13:00Z），不是 08:00。
    november = _view(rendered, datetime(2026, 11, 3, tzinfo=timezone.utc), datetime(2026, 11, 5, tzinfo=timezone.utc), tz=NY)
    assert november == ["11-04 09:00"]
    assert ics_recurrence.expand_resource_window(
        ics_recurrence.parse_ics_resource(rendered), datetime(2026, 11, 3, tzinfo=timezone.utc), datetime(2026, 11, 5, tzinfo=timezone.utc), display_tz=NY,
    )[0].start_at == datetime(2026, 11, 4, 14, 0, tzinfo=timezone.utc)

    # patch_ics_master 直接喂东京 tzinfo 的 start_at 也是同样结果；UTC 写法（Z）的资源保持 UTC 写法。
    patched = ics_recurrence.patch_ics_master(
        ny_ics, title="renamed", start_at=row_start, end_at=parsed["end_at"].astimezone(JST), tz_name="Asia/Tokyo",
    )
    assert "DTSTART;TZID=America/New_York:20260318T090000" in patched.split("\r\n")
    utc_ics = ny_ics.replace("DTSTART;TZID=America/New_York:20260318T090000", "DTSTART:20260318T130000Z").replace("DTEND;TZID=America/New_York:20260318T100000", "DTEND:20260318T140000Z")
    assert "DTSTART:20260318T130000Z" in ics_recurrence.patch_ics_master(
        utc_ics, title="renamed", start_at=row_start, end_at=parsed["end_at"].astimezone(JST),
    ).split("\r\n")


def _probe2_series() -> str:
    """Doubao probe2：周会 COUNT=5，12-08 与 12-22 被 EXDATE，12-29 那场另有改期例外。"""
    return "\r\n".join([
        "BEGIN:VCALENDAR", "BEGIN:VTIMEZONE", "TZID:Asia/Tokyo", "BEGIN:STANDARD", "TZOFFSETFROM:+0900", "TZOFFSETTO:+0900", "TZNAME:JST",
        "DTSTART:19700101T000000", "END:STANDARD", "END:VTIMEZONE",
        "BEGIN:VEVENT", "UID:probe2", "DTSTART;TZID=Asia/Tokyo:20261201T100000", "DTEND;TZID=Asia/Tokyo:20261201T110000", "SUMMARY:周会",
        "RRULE:FREQ=WEEKLY;COUNT=5", "EXDATE;TZID=Asia/Tokyo:20261208T100000", "EXDATE;TZID=Asia/Tokyo:20261222T100000", "X-EXT:keep",
        "BEGIN:VALARM", "ACTION:DISPLAY", "TRIGGER:-PT15M", "DESCRIPTION:提醒", "END:VALARM", "END:VEVENT",
        "BEGIN:VEVENT", "UID:probe2", "RECURRENCE-ID;TZID=Asia/Tokyo:20261229T100000",
        "DTSTART;TZID=Asia/Tokyo:20261229T160000", "DTEND;TZID=Asia/Tokyo:20261229T170000", "SUMMARY:周会 x", "END:VEVENT",
        "END:VCALENDAR",
    ])


def _visible(ics: str) -> list[str]:
    lo, hi = datetime(2026, 11, 25, tzinfo=JST), datetime(2027, 3, 10, tzinfo=JST)
    return sorted(_view(ics, lo, hi))


def test_r2_following_split_carries_future_exdates_rdates_and_overrides():
    """P0-2：scope=following 拆出的新串带走分裂点之后的 EXDATE / RDATE / 例外块，被取消的实例不复活，改期不丢。"""
    src = _probe2_series()
    before = _visible(src)
    assert before == ["12-01 10:00", "12-15 10:00", "12-29 16:00[周会 x]"]

    old, new = ics_recurrence.truncate_ics_following(
        src, datetime(2026, 12, 15, 10, 0, tzinfo=JST),
        new_event={"uid": "n2", "title": "周会", "start_at": datetime(2026, 12, 15, 10, 0, tzinfo=JST), "end_at": datetime(2026, 12, 15, 11, 0, tzinfo=JST)},
    )
    assert _visible(old) == ["12-01 10:00"]
    assert _visible(new) == ["12-15 10:00", "12-29 16:00[周会 x]"]  # 12-22 仍被排除，12-29 的改期还在
    assert sorted(_visible(old) + _visible(new)) == before          # 用户看到的实例集合严格守恒

    new_lines = new.split("\r\n")
    assert new_lines.count("RRULE:FREQ=WEEKLY;COUNT=3") == 1       # 5 场里旧串用掉 2 个规则槽位，新串剩 3
    assert "EXDATE;TZID=Asia/Tokyo:20261222T100000" in new_lines    # 未来的 EXDATE 迁移过来
    assert "EXDATE;TZID=Asia/Tokyo:20261208T100000" not in new_lines  # 过去的留在旧串
    assert "RECURRENCE-ID;TZID=Asia/Tokyo:20261229T100000" in new_lines
    assert new_lines.count("BEGIN:VALARM") == 1 and new_lines.count("BEGIN:VTIMEZONE") == 1
    assert "X-EXT:keep" in new_lines
    assert {ln for ln in new_lines if ln.startswith("UID:")} == {"UID:n2"}  # 迁移来的例外块改挂到新串的 UID

    old_lines = old.split("\r\n")
    assert "RRULE:FREQ=WEEKLY;UNTIL=20261215T005959Z" in old_lines   # 12-15 10:00 JST 的前一秒
    assert "EXDATE;TZID=Asia/Tokyo:20261208T100000" in old_lines
    assert "EXDATE;TZID=Asia/Tokyo:20261222T100000" not in old_lines
    assert all(not ln.startswith("RECURRENCE-ID") for ln in old_lines)

    # RDATE 也要按分裂点归队。
    with_rdate = src.replace("X-EXT:keep", "X-EXT:keep\r\nRDATE;TZID=Asia/Tokyo:20261210T150000\r\nRDATE;TZID=Asia/Tokyo:20261220T150000")
    old_r, new_r = ics_recurrence.truncate_ics_following(
        with_rdate, datetime(2026, 12, 15, 10, 0, tzinfo=JST),
        new_event={"uid": "n3", "title": "周会", "start_at": datetime(2026, 12, 15, 10, 0, tzinfo=JST), "end_at": datetime(2026, 12, 15, 11, 0, tzinfo=JST)},
    )
    assert sorted(_visible(old_r) + _visible(new_r)) == sorted(_visible(with_rdate))
    assert any(ln.startswith("RDATE") and "20261210T150000" in ln for ln in old_r.split("\r\n"))
    assert any(ln.startswith("RDATE") and "20261220T150000" in ln for ln in new_r.split("\r\n"))


def test_r2_following_split_count_is_conserved_by_rule_slots():
    """P0-2 / Doubao P1-2：COUNT 按规则槽位守恒，不按「扣除 EXDATE 后的可见数」。

    规则 6 场：12-01、08、15、22、29、01-05，其中 12-08 与 12-22 被 EXDATE。从 12-15 拆：旧串用掉 2 个规则槽位
    （12-01、12-08，被排除的那场也占一个 COUNT），新串 COUNT=4 是 12-15、22（排除）、29、01-05。
    若按可见数算（6 - 1 = 5），新串会多出 01-12 那一场。
    """
    src = _vevent("c", "FREQ=WEEKLY;COUNT=6", "EXDATE;TZID=Asia/Tokyo:20261208T100000\r\nEXDATE;TZID=Asia/Tokyo:20261222T100000\r\n")
    before = _visible(src)
    assert before == sorted(["12-01 10:00", "12-15 10:00", "12-29 10:00", "01-05 10:00"])

    old, new = ics_recurrence.truncate_ics_following(
        src, datetime(2026, 12, 15, 10, 0, tzinfo=JST),
        new_event={"uid": "n", "title": "周会", "start_at": datetime(2026, 12, 15, 10, 0, tzinfo=JST), "end_at": datetime(2026, 12, 15, 11, 0, tzinfo=JST)},
    )
    assert "RRULE:FREQ=WEEKLY;COUNT=4" in new.split("\r\n")
    assert _visible(old) == ["12-01 10:00"]
    assert _visible(new) == sorted(["12-15 10:00", "12-29 10:00", "01-05 10:00"])   # 没有 01-12：COUNT 数的是规则槽位
    assert sorted(_visible(old) + _visible(new)) == before


def test_r2_following_split_shifts_carried_dates_and_keeps_uid_from_first_instance():
    """P0-2：新串改了时间时，迁移过来的 EXDATE / RECURRENCE-ID 同样平移；从第一场拆分时沿用原 UID。"""
    src = _probe2_series()
    _old, new = ics_recurrence.truncate_ics_following(
        src, datetime(2026, 12, 15, 10, 0, tzinfo=JST),
        new_event={"uid": "n", "title": "周会", "start_at": datetime(2026, 12, 15, 12, 0, tzinfo=JST), "end_at": datetime(2026, 12, 15, 13, 0, tzinfo=JST)},
    )
    assert "EXDATE;TZID=Asia/Tokyo:20261222T120000" in new.split("\r\n")
    assert "RECURRENCE-ID;TZID=Asia/Tokyo:20261229T120000" in new.split("\r\n")
    assert _visible(new) == ["12-15 12:00", "12-29 16:00[周会 x]"]  # 例外块自己的时间不被改写

    # 从第一场就分裂：旧串不复存在，新串就是这条日程，UID 与行上的 uid 保持一致。
    old_none, new_first = ics_recurrence.truncate_ics_following(
        src, datetime(2026, 12, 1, 10, 0, tzinfo=JST),
        new_event={"uid": "brand-new-uid", "title": "周会", "start_at": datetime(2026, 12, 1, 10, 0, tzinfo=JST), "end_at": datetime(2026, 12, 1, 11, 0, tzinfo=JST)},
    )
    assert old_none is None
    assert {ln for ln in new_first.split("\r\n") if ln.startswith("UID:")} == {"UID:probe2"}


def test_r2_new_override_inherits_the_master_alarm():
    """P1-4：scope=one 新建的例外块带上主事件的 VALARM，改期的那一场照样提前提醒。"""
    master = _vevent("a", "FREQ=WEEKLY;COUNT=4", "BEGIN:VALARM\r\nACTION:DISPLAY\r\nTRIGGER:-PT15M\r\nDESCRIPTION:提醒\r\nEND:VALARM\r\n")
    patched = ics_recurrence.upsert_ics_override(
        master, datetime(2026, 12, 8, 10, 0, tzinfo=JST),
        title="改期", start_at=datetime(2026, 12, 9, 14, 0, tzinfo=JST), end_at=datetime(2026, 12, 9, 15, 0, tzinfo=JST), all_day=False,
    )
    master_block, override_block = patched.split("END:VEVENT")[:2]
    assert "BEGIN:VALARM" in master_block and "TRIGGER:-PT15M" in master_block
    assert "BEGIN:VALARM" in override_block and "TRIGGER:-PT15M" in override_block
    assert "RECURRENCE-ID;TZID=Asia/Tokyo:20261208T100000" in override_block


def test_r2_second_edit_and_delete_by_the_moved_occurrence_start_stay_accurate():
    """P1-8：响应里的 occurrence_start 是改期后的开始时间。调用方回传它再改 / 再删，不能打偏、不能留下重复实例。"""
    master = _vevent("a", "FREQ=WEEKLY;COUNT=4")
    original = datetime(2026, 12, 8, 10, 0, tzinfo=JST)
    moved = datetime(2026, 12, 9, 14, 0, tzinfo=JST)   # 第一次改期后的开始时间 = 响应里的 occurrence_start
    lo, hi = datetime(2026, 12, 1, tzinfo=JST), datetime(2027, 1, 10, tzinfo=JST)

    once = ics_recurrence.upsert_ics_override(master, original, title="moved", start_at=moved, end_at=moved + timedelta(hours=1), all_day=False)
    assert _view(once, lo, hi) == ["12-01 10:00", "12-09 14:00[moved]", "12-15 10:00", "12-22 10:00"]

    # 用改期后的开始时间再改一次：只有一场被改，不会多出第二场。
    twice = ics_recurrence.upsert_ics_override(once, moved, title="moved2", start_at=datetime(2026, 12, 10, 16, 0, tzinfo=JST), end_at=datetime(2026, 12, 10, 17, 0, tzinfo=JST), all_day=False)
    assert _view(twice, lo, hi) == ["12-01 10:00", "12-10 16:00[moved2]", "12-15 10:00", "12-22 10:00"]

    # 用改期后的开始时间删：那一场消失。
    gone = ics_recurrence.add_ics_exdate(twice, datetime(2026, 12, 10, 16, 0, tzinfo=JST))
    assert _view(gone, lo, hi) == ["12-01 10:00", "12-15 10:00", "12-22 10:00"]
    assert "EXDATE;TZID=Asia/Tokyo:20261208T100000" in gone.split("\r\n")   # EXDATE 钉的是原实例


def test_r2_override_only_put_merges_into_the_series_instead_of_replacing_it():
    """P0-4（Doubao probe3）：CalDAV 客户端只 PUT 一个 RECURRENCE-ID 例外块（改期 / 取消单次）时，主串 RRULE 不被洗掉。"""
    master = _vevent("ov1", "FREQ=WEEKLY;COUNT=4")
    reschedule = (
        "BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nUID:ov1\r\nRECURRENCE-ID;TZID=Asia/Tokyo:20261208T100000\r\n"
        "DTSTART;TZID=Asia/Tokyo:20261209T140000\r\nDTEND;TZID=Asia/Tokyo:20261209T150000\r\nSUMMARY:只发改期块\r\nEND:VEVENT\r\nEND:VCALENDAR"
    )
    parsed = ics_recurrence.parse_ics_resource(reschedule)
    assert parsed.has_master is False and len(parsed.overrides) == 1

    merged = ics_recurrence.merge_ics_put(master, reschedule)
    assert "RRULE:FREQ=WEEKLY;COUNT=4" in merged.split("\r\n")
    lo, hi = datetime(2026, 12, 1, tzinfo=JST), datetime(2027, 1, 10, tzinfo=JST)
    assert _view(merged, lo, hi) == ["12-01 10:00", "12-09 14:00[只发改期块]", "12-15 10:00", "12-22 10:00"]

    cancel = (
        "BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nUID:ov1\r\nRECURRENCE-ID;TZID=Asia/Tokyo:20261215T100000\r\n"
        "DTSTART;TZID=Asia/Tokyo:20261215T100000\r\nDTEND;TZID=Asia/Tokyo:20261215T110000\r\nSTATUS:CANCELLED\r\nSUMMARY:取消这一场\r\nEND:VEVENT\r\nEND:VCALENDAR"
    )
    cancelled = ics_recurrence.merge_ics_put(merged, cancel)
    assert "RRULE:FREQ=WEEKLY;COUNT=4" in cancelled.split("\r\n")
    assert _view(cancelled, lo, hi) == ["12-01 10:00", "12-09 14:00[只发改期块]", "12-22 10:00"]
    # 同一场再次提交是替换，不是追加。
    again = ics_recurrence.merge_ics_put(cancelled, cancel)
    assert again.split("\r\n").count("RECURRENCE-ID;TZID=Asia/Tokyo:20261215T100000") == 1
    # 传的是完整资源时按整体覆盖处理，不走合并。
    full = master.replace("SUMMARY:周会", "SUMMARY:整串改名")
    assert ics_recurrence.merge_ics_put(master, full) == full


class _BrokenSealer:
    """模拟 Sealer 未就绪：open() 抛的不是 ValueError。"""

    def open(self, value: str) -> str:
        raise RuntimeError("seal key not loaded")

    def seal(self, value: str) -> str:
        return value


def test_r2_render_event_ics_survives_a_sealer_that_cannot_open():
    """P0-3 / Doubao P2-3：Sealer 未就绪或密文损坏时，CalDAV GET 退回按行字段渲染，不变成 500。"""
    row = {
        "id": "caldav/default/x", "event_id": "x", "uid": "x", "summary": "enc:summary", "location": "", "description": "",
        "start_at": datetime(2026, 12, 1, 10, 0, tzinfo=JST), "end_at": datetime(2026, 12, 1, 11, 0, tzinfo=JST),
        "all_day": False, "status": "confirmed", "html_link": "", "raw_ics": "enc:v1:garbage",
        "created_at": datetime(2026, 12, 1, tzinfo=timezone.utc), "updated_at": datetime(2026, 12, 1, tzinfo=timezone.utc),
    }
    # 连标题都解不开时同样不能 500：退回一个结构完整的资源。
    rendered = caldav.render_event_ics(row, _BrokenSealer())
    assert rendered.startswith("BEGIN:VCALENDAR") and "DTSTART;TZID=Asia/Tokyo:20261201T100000" in rendered


def test_r2_put_recognises_an_override_only_resource():
    """P0-4：parse_ics_vevent 暴露 has_master，PUT 处理器据此区分「单次例外块」和「整条资源」。"""
    reschedule = (
        "BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nUID:ov1\r\nRECURRENCE-ID;TZID=Asia/Tokyo:20261208T100000\r\n"
        "DTSTART;TZID=Asia/Tokyo:20261209T140000\r\nDTEND;TZID=Asia/Tokyo:20261209T150000\r\nSUMMARY:只发改期块\r\nEND:VEVENT\r\nEND:VCALENDAR"
    )
    assert caldav.parse_ics_vevent(reschedule)["has_master"] is False
    assert caldav.parse_ics_vevent(_vevent("a", "FREQ=WEEKLY"))["has_master"] is True
    # 整条资源标成取消（没有例外块）才是删除整条日程。
    whole_cancel = _vevent("a", "FREQ=WEEKLY").replace("SUMMARY:周会", "SUMMARY:周会\r\nSTATUS:CANCELLED")
    assert caldav.parse_ics_vevent(whole_cancel)["has_master"] is True
    assert caldav.parse_ics_vevent(whole_cancel)["status"] == "cancelled"


def test_r2_recurrence_patching_reports_corrupt_ics_as_a_client_error():
    """P1-7：存储里的 .ics 有 RRULE 字样但 DTSTART 非法时，改 / 删返回 400，不是未捕获的 500。"""
    corrupt = "BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nUID:bad\r\nRRULE:FREQ=DAILY\r\nDTSTART:NOT_A_DATE\r\nEND:VEVENT\r\nEND:VCALENDAR"
    assert ics_recurrence.ics_has_recurrence(corrupt) is True
    for patch in (
        lambda: ics_recurrence.upsert_ics_override(corrupt, datetime(2026, 12, 1, tzinfo=JST), title="x", start_at=datetime(2026, 12, 2, tzinfo=JST), end_at=None, all_day=False),
        lambda: ics_recurrence.add_ics_exdate(corrupt, datetime(2026, 12, 1, tzinfo=JST)),
        lambda: ics_recurrence.truncate_ics_following(corrupt, datetime(2026, 12, 1, tzinfo=JST), new_event=None),
        lambda: ics_recurrence.patch_ics_master(corrupt, title="x"),
    ):
        with pytest.raises(ValueError):
            patch()
    # 路由层把这些异常统一翻译成 400 invalid_recurrence_ics。
    resp = calendar_hub._invalid_ics_response(lambda code, body: (code, body), ValueError("不认识的 iCalendar 时间格式"))
    assert resp[0] == 400 and resp[1]["error"] == "invalid_recurrence_ics"


@pytest.mark.asyncio
async def test_r2_remind_filters_in_sql_and_uses_the_session_timezone():
    """P1-6 / P2-4：remind() 的 SQL 自己排除全天和已提醒过的行，不再把它们取出来解密；标题钟点按会话时区。"""
    sealer = _sealer()
    def make(rid: str, start: datetime, *, all_day: bool = False, reminded: bool = False, raw: str = "") -> dict[str, Any]:
        return {
            "id": rid, "uid": rid, "event_id": rid, "account": "local", "source_kind": "local", "series_id": "", "status": "confirmed",
            "summary": sealer.seal(f"日程 {rid}"), "location": "", "description": "", "html_link": "",
            "start_at": start, "end_at": start + timedelta(hours=1), "all_day": all_day,
            "reminded_at": datetime.now(timezone.utc) if reminded else None, "raw_ics": sealer.seal(raw) if raw else "",
        }
    soon = datetime(2026, 12, 8, 10, 10, tzinfo=JST)
    conn = _RemindConn([
        make("soon", soon),
        make("all-day", datetime(2026, 12, 8, 0, 0, tzinfo=JST), all_day=True),
        make("reminded", soon, reminded=True),
    ], session_tz="America/New_York")

    async def _fake_ingest(conn_, sealer_, **kw):
        conn_.ingested.append(kw)
        return {"id": 1, "created": True}

    from hakoniwa import events as events_mod
    original = events_mod.ingest
    events_mod.ingest = _fake_ingest
    try:
        assert await gcal.remind(conn, sealer, datetime(2026, 12, 8, 10, 5, tzinfo=JST)) == 1
    finally:
        events_mod.ingest = original
    assert [r["id"] for r in conn.fetched] == ["soon"]                 # 全天与已提醒的行在 SQL 层就被排除
    sql = conn.sql_seen.upper()
    assert "NOT ALL_DAY" in sql and "REMINDED_AT IS NULL" in sql       # 两个条件都在外层 WHERE
    # 10:10 JST = 20:10（前一天）纽约时间：标题用的是会话时区的钟点，不是写死的东京时间。
    assert conn.ingested[0]["title"] == "20:10 日程 soon"


class _RemindConn:
    def __init__(self, rows: list[dict[str, Any]], *, session_tz: str) -> None:
        self.rows = rows
        self.session_tz = session_tz
        self.fetched: list[dict[str, Any]] = []
        self.sql_seen = ""
        self.ingested: list[dict[str, Any]] = []

    async def fetchval(self, sql: str, *args: Any) -> str:
        del sql, args
        return self.session_tz

    async def fetch(self, sql: str, *args: Any) -> list[dict[str, Any]]:
        self.sql_seen = sql
        win_lo, win_hi = args
        for r in self.rows:
            if r["status"] == "cancelled" or r["all_day"] or r["reminded_at"] is not None:
                continue                      # NOT all_day AND reminded_at IS NULL
            if win_lo < r["start_at"] <= win_hi or (r["raw_ics"] and r["start_at"] <= win_hi and not r["series_id"] and r["source_kind"] != "gcal"):
                self.fetched.append(r)
        return list(self.fetched)

    async def execute(self, sql: str, *args: Any) -> None:
        del sql, args


def test_r2_recurring_rows_are_never_pushed_to_google_as_a_single_event():
    """P1-5 + W10 R-B1-08/19：recurrence_plaintext 区分「没有规则」「合法重复」「密文损坏/非法 ICS」，损坏密文绝不退成单次。"""
    sealer = _sealer()
    def row(raw: str) -> dict[str, Any]:
        return {"raw_ics": sealer.seal(raw) if raw else ""}
    single = "BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nUID:s\r\nDTSTART;TZID=Asia/Tokyo:20261201T100000\r\nEND:VEVENT\r\nEND:VCALENDAR"
    assert gcal.recurrence_plaintext(row(""), sealer) == ("", "")
    p_single, err_single = gcal.recurrence_plaintext(row(single), sealer)
    assert err_single == "" and ics_recurrence.ics_has_recurrence(p_single) is False
    p_rec, err_rec = gcal.recurrence_plaintext(row(_vevent("r", "FREQ=WEEKLY")), sealer)
    assert err_rec == "" and ics_recurrence.ics_has_recurrence(p_rec) is True
    # R-B1-19: 非 enc: 前缀旧明文 raw_ics 兼容照常解析
    p_plain, err_plain = gcal.recurrence_plaintext({"raw_ics": single}, sealer)
    assert err_plain == "" and p_plain == single
    # R-B1-08: 损坏密文返回 corrupt_ics，Google 行判定为只读且不可写
    assert gcal.recurrence_plaintext({"raw_ics": "enc:v1:garbage"}, sealer) == ("", "corrupt_ics")
    bad_gcal = {"account": "owner@example.com", "calendar_id": "primary", "organizer_self": True, "raw_ics": "enc:v1:garbage"}
    assert gcal.is_gcal_recurring(bad_gcal, sealer) is True
    assert gcal.readonly_reason(bad_gcal, sealer) != ""


class _RouteTx:
    def __init__(self, conn: "_RouteConn") -> None:
        self.conn = conn

    async def start(self) -> None:
        self.conn.in_tx = True

    async def commit(self) -> None:
        self.conn.in_tx = False

    async def rollback(self) -> None:
        self.conn.in_tx = False


class _RouteConn:
    """路由测试替身：锁行、只读检查和写入都在同一个事务里。"""

    def __init__(self, row: dict[str, Any] | None) -> None:
        self.row = row
        self.in_tx = False

    def transaction(self) -> _RouteTx:
        return _RouteTx(self)

    def is_in_transaction(self) -> bool:
        return self.in_tx

    async def fetch(self, sql: str, *args: Any) -> list[dict[str, Any]]:
        del sql, args
        return []

    async def fetchrow(self, sql: str, *args: Any) -> dict[str, Any] | None:
        if self.row is not None and args and "calendar_events" in sql and self.row["id"] == args[0]:
            return self.row
        return None


class _RoutePool:
    def __init__(self, conn: _RouteConn) -> None:
        self.conn = conn

    def acquire(self) -> Any:
        conn = self.conn

        class _Ctx:
            async def __aenter__(self) -> _RouteConn:
                return conn

            async def __aexit__(self, *exc: Any) -> bool:
                return False

        return _Ctx()


class _RouteRequest:
    def __init__(self, body: dict[str, Any] | None = None, params: dict[str, str] | None = None, path_id: str = "") -> None:
        self._body = body
        self.query_params = params or {}
        self.path_params = {"event_id": path_id}

    async def json(self) -> dict[str, Any] | None:
        return self._body


class _NoHttp:
    async def __aenter__(self) -> "_NoHttp":
        return self

    async def __aexit__(self, *exc: Any) -> bool:
        return False


@contextlib.contextmanager
def _calendar_routes(row: dict[str, Any] | None, saved: list[dict[str, Any]], sealer: Any) -> Iterator[dict[str, Any]]:
    """用内存替身搭出真实的路由处理器：请求解析、读行、调用引擎、异常翻译这一整段都会真的执行。

    保存 / 删除被替身接住并记进 `saved`，所以不需要数据库就能验证路由层到底往库里写了什么。
    """
    import types

    async def _fake_save(conn: Any, sealer_: Any, **kw: Any) -> tuple[dict[str, Any], bool, str]:
        saved.append(kw)
        return {**row, "id": kw.get("rid") or "new-row", "uid": kw.get("uid") or (row or {}).get("uid", "")}, False, "local"

    async def _fake_delete(conn: Any, sealer_: Any, **kw: Any) -> tuple[bool, str]:
        saved.append({"deleted": True, **kw})
        return True, "local"

    from hakoniwa import streams
    real = (caldav.save_owner_event, caldav.delete_owner_event, streams.publish_space_event)
    caldav.save_owner_event, caldav.delete_owner_event, streams.publish_space_event = _fake_save, _fake_delete, (lambda *a, **k: None)
    try:
        state = types.SimpleNamespace(pool=_RoutePool(_RouteConn(row)), sealer=sealer, settings=types.SimpleNamespace(timezone="Asia/Tokyo"))
        yield {(r.path, method): r.endpoint for r in calendar_hub.build_routes(
            api_wrap=lambda *a, **k: (lambda f: f), state=state, body_fn=lambda req: req.json(),
            json_fn=lambda code, body: (code, body), today_fn=lambda: date(2026, 12, 1), http_factory=lambda: _NoHttp(),
        ) for method in r.methods}
    finally:
        caldav.save_owner_event, caldav.delete_owner_event, streams.publish_space_event = real


def _stored_row(sealer: Any, raw_ics: str, rid: str = "local/hakoniwa/r1", uid: str = "good") -> dict[str, Any]:
    return {
        "id": rid, "uid": uid, "event_id": uid, "account": "local", "calendar_id": "local", "seq": 1, "etag": '"e1"',
        "summary": sealer.seal("周会"), "location": sealer.seal("会议室"), "description": "",
        "start_at": datetime(2026, 12, 1, 10, tzinfo=JST), "end_at": datetime(2026, 12, 1, 11, tzinfo=JST), "all_day": False,
        "status": "confirmed", "source_kind": "local", "series_id": "", "series_rule": "", "raw_ics": sealer.seal(raw_ics),
        "sync_state": "local_only", "organizer_self": True, "html_link": "", "attendees": "",
    }


def _edit_body(**extra: Any) -> dict[str, Any]:
    return {"id": "local/hakoniwa/r1", "date": "2026-12-01", "all_day": False, "start_time": "10:00", "end_time": "11:00", "title": "周会", **extra}


@pytest.mark.asyncio
async def test_w10_routes_reject_corrupt_ics_and_missing_or_invalid_recurrence_id():
    """W10 R-B1-07/11/12/13：密文损坏回 400；缺失、非法或不属于该系列的 recurrence_id 全部 400 拒绝，绝不回退第一场。"""
    sealer = _sealer()
    corrupt_row = {**_stored_row(sealer, _vevent("c", "FREQ=WEEKLY;COUNT=3")), "raw_ics": "enc:v1:garbage"}
    saved: list[dict[str, Any]] = []
    with _calendar_routes(corrupt_row, saved, sealer) as routes:
        res_p = await routes["/api/space/calendar/events", "PATCH"](_RouteRequest(_edit_body(scope="one", recurrence_id="2026-12-01T01:00:00+00:00")), None)
        assert res_p[0] == 400 and res_p[1]["error"] == "invalid_recurrence_ics"
        res_d = await routes["/api/space/calendar/events/{event_id:path}", "DELETE"](
            _RouteRequest(None, {"scope": "one", "recurrence_id": "2026-12-01T01:00:00+00:00"}, "local/hakoniwa/r1"), None,
        )
        assert res_d[0] == 400 and res_d[1]["error"] == "invalid_recurrence_ics"
    assert saved == []

    good_row = _stored_row(sealer, _vevent("good", "FREQ=WEEKLY;COUNT=4"))
    with _calendar_routes(good_row, saved, sealer) as routes:
        for bad_occ in ("", "not-a-date", "2026-13-45", "2026-12-03T10:00:00+09:00"):
            for scope in ("one", "following", "all"):
                body = _edit_body(scope=scope, **({"recurrence_id": bad_occ} if bad_occ else {}))
                rp = await routes["/api/space/calendar/events", "PATCH"](_RouteRequest(body), None)
                assert rp[0] == 400 and rp[1]["error"] == "invalid_recurrence_id", (bad_occ, scope, rp)
            for scope in ("one", "following"):
                params = {"scope": scope, **({"recurrence_id": bad_occ} if bad_occ else {})}
                rd = await routes["/api/space/calendar/events/{event_id:path}", "DELETE"](
                    _RouteRequest(None, params, "local/hakoniwa/r1"), None,
                )
                assert rd[0] == 400 and rd[1]["error"] == "invalid_recurrence_id", (bad_occ, scope, rd)
    assert saved == []


@pytest.mark.asyncio
async def test_r2_routes_answer_400_instead_of_500_on_corrupt_stored_ics():
    """P1-7（路由层）：存储里的 .ics 坏了（有 RRULE 字样但 DTSTART 非法）时，网页的改和删都回 400，不落库。"""
    sealer = _sealer()
    corrupt = "BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nUID:bad\r\nRRULE:FREQ=DAILY\r\nDTSTART:NOT_A_DATE\r\nEND:VEVENT\r\nEND:VCALENDAR"
    saved: list[dict[str, Any]] = []
    with _calendar_routes(_stored_row(sealer, corrupt), saved, sealer) as routes:
        patch = await routes["/api/space/calendar/events", "PATCH"](_RouteRequest(_edit_body(scope="all")), None)
        assert patch[0] == 400 and patch[1]["error"] == "invalid_recurrence_ics"
        delete = await routes["/api/space/calendar/events/{event_id:path}", "DELETE"](
            _RouteRequest(None, {"scope": "one", "recurrence_id": "2026-12-08T01:00:00+00:00"}, "local/hakoniwa/r1"), None,
        )
        assert delete[0] == 400 and delete[1]["error"] == "invalid_recurrence_ics"
    assert saved == []


@pytest.mark.asyncio
async def test_r2_route_update_keeps_master_row_and_honours_recurrence_id_over_occurrence_start():
    """路由层：单次改期不污染主行；recurrence_id 优先于改期后的 occurrence_start；首实例分裂不改行上的 uid。"""
    sealer = _sealer()
    lo, hi = datetime(2026, 12, 1, tzinfo=JST), datetime(2027, 1, 1, tzinfo=JST)
    row = _stored_row(sealer, _vevent("good", "FREQ=WEEKLY;COUNT=4"))
    saved: list[dict[str, Any]] = []

    # scope=one：把 12-08 那一场改到 12-09 14:00。主行的标题、地点、起止时间原样传给保存。
    with _calendar_routes(row, saved, sealer) as routes:
        res = await routes["/api/space/calendar/events", "PATCH"](_RouteRequest(_edit_body(
            scope="one", occurrence_start="2026-12-08T10:00:00+09:00", date="2026-12-09", start_time="14:00", end_time="15:00",
        )), None)
    assert res[0] == 200 and res[1]["event"]["changed"] == 1
    assert (saved[-1]["start_at"], saved[-1]["end_at"], saved[-1]["title"], saved[-1]["location"]) == (row["start_at"], row["end_at"], "周会", "会议室")
    assert _view(saved[-1]["raw_ics"], lo, hi) == ["12-01 10:00", "12-09 14:00[周会]", "12-15 10:00", "12-22 10:00"]

    # 请求里同时带了改期后的 occurrence_start 和原 recurrence_id：以 recurrence_id 为准，改的是 12-15 那一场。
    saved.clear()
    with _calendar_routes(row, saved, sealer) as routes:
        res2 = await routes["/api/space/calendar/events", "PATCH"](_RouteRequest(_edit_body(
            scope="one", occurrence_start="2026-12-09T14:00:00+09:00", recurrence_id="2026-12-15T01:00:00+00:00",
            date="2026-12-16", start_time="14:00", end_time="15:00",
        )), None)
    assert res2[0] == 200
    written = _view(saved[-1]["raw_ics"], lo, hi)
    assert "12-16 14:00[周会]" in written and "12-15 10:00" not in written and "12-08 10:00" in written

    # 从第一场就做 following：按原行保存（不带 uid），资源里的 UID 仍是原来的，行上的 uid 和 CalDAV href 保持一致。
    saved.clear()
    with _calendar_routes(row, saved, sealer) as routes:
        res3 = await routes["/api/space/calendar/events", "PATCH"](_RouteRequest(_edit_body(
            scope="following", recurrence_id="2026-12-01T01:00:00+00:00", date="2026-12-02", start_time="10:00", end_time="11:00",
        )), None)
    assert res3[0] == 200 and res3[1]["event"]["changed"] == 1
    assert "uid" not in saved[-1] and saved[-1]["rid"] == row["id"]
    assert {ln for ln in saved[-1]["raw_ics"].split("\r\n") if ln.startswith("UID:")} == {"UID:good"}


@pytest.mark.asyncio(loop_scope="session")
async def test_pg_e2e_calendar_recurrence_scopes_caldav_and_remind(pool, clean, settings, monkeypatch):
    """端到端 PG16 集成测试：验证 203 部分索引、CalDAV 周期无损往返、Web scope=one/following/all 与 gcal.remind。"""
    import base64
    import httpx
    from fakes import FakeHub, FakeNenrin
    from hakoniwa import insight, loop, nenrin

    fake = FakeNenrin()
    hub = FakeHub()
    real_nenrin, real_loop, real_insight = nenrin.NenrinClient, loop.LoopClient, insight.client
    monkeypatch.setattr(server, "NenrinClient", lambda s: real_nenrin(s, transport=httpx.MockTransport(fake.handler)))
    monkeypatch.setattr(loop, "LoopClient", lambda s: real_loop(s, transport=httpx.MockTransport(hub.handler)))
    monkeypatch.setattr(
        insight, "client",
        lambda st_cfg, transport=None, timeout=60.0: real_insight(
            st_cfg, transport=httpx.MockTransport(lambda req: httpx.Response(200, json={"items": [], "results": [], "content": ""})), timeout=timeout,
        ),
    )

    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        idx = await conn.fetchval(
            "SELECT indexname FROM pg_indexes WHERE tablename='calendar_events' AND indexname='calendar_events_raw_ics_start_idx'"
        )
        assert idx == "calendar_events_raw_ics_start_idx"

    s = settings.model_copy(update={"dev_owner": True})
    owner_hdrs = {"Cf-Access-Authenticated-User-Email": "owner@example.com", "Origin": s.origin}
    weekly_ics = "\r\n".join([
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Apple Inc.//macOS 15//EN",
        "BEGIN:VEVENT",
        "UID:pg-weekly-class",
        "DTSTART;TZID=Asia/Tokyo:20261102T100000",
        "DTEND;TZID=Asia/Tokyo:20261102T113000",
        "SUMMARY:声学必修课",
        "LOCATION:63号馆 201",
        "RRULE:FREQ=WEEKLY;BYDAY=MO;COUNT=8",
        "BEGIN:VALARM",
        "ACTION:DISPLAY",
        "TRIGGER:-PT10M",
        "DESCRIPTION:上课提醒",
        "END:VALARM",
        "END:VEVENT",
        "END:VCALENDAR",
        "",
    ])

    with TestClient(server.build_app(s), client=("127.0.0.1", 5000)) as tc:
        tok = tc.post("/api/space/calendar/caldav-token", headers=owner_hdrs, json={"rotate": False}).json()["token"]
        dav_hdrs = {"Authorization": "Basic " + base64.b64encode(f"owner:{tok}".encode()).decode()}

        # 1. CalDAV PUT 写入周期日程
        r_put = tc.put(
            "/dav/calendar/calendars/default/pg-weekly-class.ics",
            headers={**dav_hdrs, "Content-Type": "text/calendar; charset=utf-8"},
            content=weekly_ics,
        )
        assert r_put.status_code == 201

        # 2. 12 月视图（远晚于 11-02 DTSTART）必须展开出 12-07 / 12-14 / 12-21
        r_cal = tc.get("/api/space/calendar?month=2026-12&selected=2026-12-07", headers=owner_hdrs)
        assert r_cal.status_code == 200
        cells = {c["date"]: c for c in r_cal.json()["cells"]}
        assert any(e["title"] == "声学必修课" and e.get("is_recurring_raw") for e in cells["2026-12-07"]["events"])
        assert any(e["title"] == "声学必修课" for e in cells["2026-12-14"]["events"])
        ev_dec7 = next(e for e in cells["2026-12-07"]["events"] if e["title"] == "声学必修课")
        assert ev_dec7["series"]["label"] == "每周"

        # 3. scope='one' 改期 12-07 到 12-08 14:00
        r_one = tc.patch(
            "/api/space/calendar/events",
            headers=owner_hdrs,
            json={
                "id": ev_dec7["id"],
                "scope": "one",
                "occurrence_start": ev_dec7["recurrence_id"],
                "title": "声学必修课（补课）",
                "date": "2026-12-08",
                "all_day": False,
                "start_time": "14:00",
                "end_time": "15:30",
                "location": "线上",
                "description": "",
            },
        )
        assert r_one.status_code == 200

        # CalDAV GET 必须同时保留原 RRULE、VALARM 与新增 RECURRENCE-ID 覆盖块
        r_get = tc.get("/dav/calendar/calendars/default/pg-weekly-class.ics", headers=dav_hdrs)
        assert r_get.status_code == 200
        assert "RRULE:FREQ=WEEKLY;BYDAY=MO;COUNT=8" in r_get.text
        assert "BEGIN:VALARM" in r_get.text
        assert "RECURRENCE-ID" in r_get.text and "声学必修课（补课）" in r_get.text

        # 4. scope='one' 删除 12-14 实例
        r_cal2 = tc.get("/api/space/calendar?month=2026-12&selected=2026-12-14", headers=owner_hdrs)
        cells2 = {c["date"]: c for c in r_cal2.json()["cells"]}
        assert not any(e["title"] == "声学必修课" for e in cells2["2026-12-07"]["events"])
        assert any(e["title"] == "声学必修课（补课）" for e in cells2["2026-12-08"]["events"])
        ev_dec14 = next(e for e in cells2["2026-12-14"]["events"] if e["title"] == "声学必修课")

        r_del1 = tc.delete(
            "/api/space/calendar/events",
            params={"id": ev_dec14["id"], "scope": "one", "occurrence_start": ev_dec14["recurrence_id"]},
            headers=owner_hdrs,
        )
        assert r_del1.status_code == 200
        # 确认 12-14 真被删掉，而 11-02 首场未被误删
        r_cal3 = tc.get("/api/space/calendar?month=2026-12&selected=2026-12-14", headers=owner_hdrs)
        cells3 = {c["date"]: c for c in r_cal3.json()["cells"]}
        assert not any(e["title"] == "声学必修课" for e in cells3["2026-12-14"]["events"])

        # 5. REPORT calendar-query 在 12-18..12-23 窗口仍能召回 12-21 的周期事件
        report_xml = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<C:calendar-query xmlns:D="DAV:" xmlns:C="urn:ietf:params:xml:ns:caldav">'
            '<D:prop><D:getetag/><C:calendar-data/></D:prop>'
            '<C:filter><C:comp-filter name="VCALENDAR"><C:comp-filter name="VEVENT">'
            '<C:time-range start="20261218T000000Z" end="20261223T000000Z"/>'
            '</C:comp-filter></C:comp-filter></C:filter></C:calendar-query>'
        )
        r_rep = tc.request(
            "REPORT", "/dav/calendar/calendars/default/",
            headers={**dav_hdrs, "Depth": "1", "Content-Type": "application/xml"},
            content=report_xml,
        )
        assert r_rep.status_code == 207
        assert "pg-weekly-class.ics" in r_rep.text

        # 6. gcal.agenda、gcal.remind 与各下游消费端（sense_distill / review_hub / living_desk / nijika_bridge）行为闭环
        async with pool.acquire() as conn:
            ag = await gcal.agenda(conn, sealer, date(2026, 12, 21), days=1)
            assert any(e["summary"] == "声学必修课" for e in ag)
            assert await gcal.remind(conn, sealer, datetime(2026, 12, 8, 13, 45, tzinfo=JST)) == 1
            assert await gcal.remind(conn, sealer, datetime(2026, 12, 8, 13, 47, tzinfo=JST)) == 0
            assert await gcal.remind(conn, sealer, datetime(2026, 12, 21, 9, 45, tzinfo=JST)) == 1

            # sense_distill._more_calendar 精准命中 12-21 的周期实例
            from hakoniwa import sense_distill
            hits = await sense_distill._more_calendar(conn, sealer, "声学必修课", on=date(2026, 12, 21), nenrin=None)
            assert any(h["on_date"] == "2026-12-21" and "声学必修课" in h["excerpt"] for h in hits)

        # 7. scope='following' 从 12-21 起改标题与时间（截断旧串 + 拆分新串），再 scope='all' 改整串标题
        r_cal3 = tc.get("/api/space/calendar?month=2026-12&selected=2026-12-21", headers=owner_hdrs)
        ev_dec21 = next(e for e in r_cal3.json()["selected_detail"]["events"] if e["title"] == "声学必修课")
        r_fol = tc.patch(
            "/api/space/calendar/events",
            headers=owner_hdrs,
            json={
                "id": ev_dec21["id"],
                "scope": "following",
                "occurrence_start": ev_dec21["recurrence_id"],
                "title": "声学专题研讨",
                "date": "2026-12-21",
                "all_day": False,
                "start_time": "16:00",
                "end_time": "17:30",
                "location": "63号馆 305",
                "description": "",
            },
        )
        assert r_fol.status_code == 200
        assert r_fol.json()["event"]["changed"] == 2
        r_cal4 = tc.get("/api/space/calendar?month=2026-12&selected=2026-12-21", headers=owner_hdrs)
        dec21_evs = r_cal4.json()["selected_detail"]["events"]
        assert any(e["title"] == "声学专题研讨" and e["start_time"] == "16:00" for e in dec21_evs)
        assert not any(e["title"] == "声学必修课" for e in dec21_evs)

        # scope='all' 改整串标题，验证旧串 11-02 / 11-09 全部同步更新且保留 RRULE
        r_all = tc.patch(
            "/api/space/calendar/events",
            headers=owner_hdrs,
            json={
                "id": ev_dec7["id"],
                "scope": "all",
                "occurrence_start": ev_dec7["recurrence_id"],
                "title": "声学必修课（总改名）",
                "date": "2026-12-07",
                "all_day": False,
                "start_time": "10:00",
                "end_time": "11:30",
                "location": "63号馆 201",
                "description": "",
            },
        )
        assert r_all.status_code == 200
        r_nov = tc.get("/api/space/calendar?month=2026-11&selected=2026-11-09", headers=owner_hdrs)
        assert any(e["title"] == "声学必修课（总改名）" for e in r_nov.json()["selected_detail"]["events"])


def test_r3_hour_earlier_shift_keeps_date_exdate_and_shifts_period_endpoints():
    """Grok R2 P1-1 + P2：只提前钟点时 VALUE=DATE 不得借位挪到前一天；RDATE;VALUE=PERIOD 的时长和起止双端均同步平移。"""
    base = "\r\n".join([
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "BEGIN:VEVENT",
        "UID:r3-date-exdate",
        "DTSTART;TZID=Asia/Tokyo:20261201T100000",
        "DTEND;TZID=Asia/Tokyo:20261201T110000",
        "SUMMARY:例会",
        "RRULE:FREQ=DAILY;COUNT=20",
        "EXDATE;VALUE=DATE:20261215",
        "RDATE;VALUE=PERIOD:20261203T060000Z/PT2H,20261204T060000Z/20261204T080000Z",
        "END:VEVENT",
        "END:VCALENDAR",
        "",
    ])
    # 1) 同天提前 1 小时（10:00 -> 09:00）：EXDATE;VALUE=DATE 仍在 12-15，PERIOD 双形式均早移 1 小时并保留 Z
    same_day = ics_recurrence.patch_ics_master(
        base,
        start_at=datetime(2026, 12, 1, 9, 0, tzinfo=JST),
        end_at=datetime(2026, 12, 1, 10, 0, tzinfo=JST),
    )
    assert "EXDATE;VALUE=DATE:20261215" in same_day
    assert "20261203T050000Z/PT2H" in same_day
    assert "20261204T050000Z/20261204T070000Z" in same_day
    occs = _view(same_day, datetime(2026, 12, 14, tzinfo=JST), datetime(2026, 12, 17, tzinfo=JST))
    assert occs == ["12-14 09:00", "12-16 09:00"]

    # 2) 后移 1 天又提前 1 小时（12-01 10:00 -> 12-02 09:00）：日历天差 +1 -> EXDATE 变为 12-16
    next_day = ics_recurrence.patch_ics_master(
        base,
        start_at=datetime(2026, 12, 2, 9, 0, tzinfo=JST),
        end_at=datetime(2026, 12, 2, 10, 0, tzinfo=JST),
    )
    assert "EXDATE;VALUE=DATE:20261216" in next_day
    assert _view(next_day, datetime(2026, 12, 14, tzinfo=JST), datetime(2026, 12, 18, tzinfo=JST)) == [
        "12-14 09:00", "12-15 09:00", "12-17 09:00",
    ]

    # 3) scope='following' 从 12-05 提前钟点到 09:00，新串里的未来 EXDATE;VALUE=DATE:20261215 仍不挪到 12-14
    _old, fol = ics_recurrence.truncate_ics_following(
        base,
        datetime(2026, 12, 5, 10, 0, tzinfo=JST),
        new_event={
            "uid": "r3-fol", "title": "例会",
            "start_at": datetime(2026, 12, 5, 9, 0, tzinfo=JST),
            "end_at": datetime(2026, 12, 5, 10, 0, tzinfo=JST),
            "all_day": False,
        },
    )
    assert fol is not None and "EXDATE;VALUE=DATE:20261215" in fol
    assert _view(fol, datetime(2026, 12, 14, tzinfo=JST), datetime(2026, 12, 17, tzinfo=JST)) == [
        "12-14 09:00", "12-16 09:00",
    ]


def test_r3_override_landing_on_natural_slot_never_hijacks_edits_or_deletes():
    """Grok R2 P1-2：12-08 改期落到 12-15 10:00 后，再按 12-15 10:00 改或删，打中本来那场 12-15，绝不误伤 12-08 例外。"""
    base = _vevent("r3-collide", "FREQ=WEEKLY;COUNT=4")
    # 12-08 改到 12-15 10:00（与自然场次重合）
    step1 = ics_recurrence.upsert_ics_override(
        base,
        datetime(2026, 12, 8, 10, 0, tzinfo=JST),
        title="moved-from-dec08",
        start_at=datetime(2026, 12, 15, 10, 0, tzinfo=JST),
        end_at=datetime(2026, 12, 15, 11, 0, tzinfo=JST),
        all_day=False,
    )
    # 针对原本的 12-15 10:00 再改期到 12-16 11:00
    step2 = ics_recurrence.upsert_ics_override(
        step1,
        datetime(2026, 12, 15, 10, 0, tzinfo=JST),
        title="should-be-dec15",
        start_at=datetime(2026, 12, 16, 11, 0, tzinfo=JST),
        end_at=datetime(2026, 12, 16, 12, 0, tzinfo=JST),
        all_day=False,
    )
    lo, hi = datetime(2026, 12, 1, tzinfo=JST), datetime(2027, 1, 1, tzinfo=JST)
    assert _view(step2, lo, hi) == [
        "12-01 10:00",
        "12-15 10:00[moved-from-dec08]",
        "12-16 11:00[should-be-dec15]",
        "12-22 10:00",
    ]
    # 对 step1 直接单次删除自然场 12-15 10:00：应保留 moved-from-dec08，移除自然 12-15
    step_del = ics_recurrence.add_ics_exdate(step1, datetime(2026, 12, 15, 10, 0, tzinfo=JST))
    assert _view(step_del, lo, hi) == [
        "12-01 10:00",
        "12-15 10:00[moved-from-dec08]",
        "12-22 10:00",
    ]


def test_r3_vtimezone_before_earliest_year_and_invalid_byweekno_byyearday_freq():
    """Grok R2 P2：无过渡年（早于首年 >1 年）不抛 IndexError；DAILY+BYWEEKNO / MONTHLY+BYYEARDAY 显式报错。"""
    vtz = ics_recurrence.CustomVTimezone(
        "X-Test-Early",
        [
            ics_recurrence.VtzObservance("STANDARD", datetime(1970, 1, 1, 0, 0), timedelta(hours=9), timedelta(hours=9), "XST"),
            ics_recurrence.VtzObservance("DAYLIGHT", datetime(1970, 3, 1, 0, 0), timedelta(hours=9), timedelta(hours=10), "XDT"),
        ],
    )
    dt1968 = datetime(1968, 6, 1, 10, 0, tzinfo=vtz)
    assert dt1968.utcoffset() == timedelta(hours=9)

    for bad_rrule in ("FREQ=DAILY;BYWEEKNO=20;COUNT=3", "FREQ=MONTHLY;BYYEARDAY=100;COUNT=3"):
        res = ics_recurrence.parse_ics_resource(_vevent("bad-by", bad_rrule))
        with pytest.raises(ics_recurrence.RecurrenceSafetyError):
            ics_recurrence.expand_resource_window(
                res, datetime(2026, 1, 1, tzinfo=JST), datetime(2026, 12, 31, tzinfo=JST), display_tz=JST,
            )


@pytest.mark.asyncio(loop_scope="session")
async def test_pg_r3_override_only_put_without_master_and_following_uid_consistency(pool, clean, settings):
    """Grok R2 P1-3 + following UID 一致性（PG16 实库）：缺主串单例外 PUT 不抛 TypeError；合并后保持 local_only；following 新行 uid 与 raw_ics UID 严格一致。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    ov_only = "\r\n".join([
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "BEGIN:VEVENT",
        "UID:missing-master-r3",
        "RECURRENCE-ID;TZID=Asia/Tokyo:20261208T100000",
        "DTSTART;TZID=Asia/Tokyo:20261209T140000",
        "DTEND;TZID=Asia/Tokyo:20261209T150000",
        "SUMMARY:孤儿改期块",
        "END:VEVENT",
        "END:VCALENDAR",
        "",
    ])
    async with pool.acquire() as conn:
        saved, created, _note = await caldav.save_owner_event(
            conn, sealer, uid="missing-master-r3", title="孤儿改期块",
            start_at=datetime(2026, 12, 9, 14, 0, tzinfo=JST),
            end_at=datetime(2026, 12, 9, 15, 0, tzinfo=JST),
            all_day=False, raw_ics=ov_only, source_kind="caldav", sync_target="auto",
        )
        assert created is True and saved["uid"] == "missing-master-r3"

        # 已有周期主串时，再收到单例外 PUT 合并后仍保持 local_only
        master_ics = _vevent("pg-merge-r3", "FREQ=WEEKLY;COUNT=4")
        await caldav.save_owner_event(
            conn, sealer, uid="pg-merge-r3", title="周会",
            start_at=datetime(2026, 12, 1, 10, 0, tzinfo=JST),
            end_at=datetime(2026, 12, 1, 11, 0, tzinfo=JST),
            all_day=False, raw_ics=master_ics, source_kind="caldav", sync_target="auto",
        )
        merged_row, _, _ = await caldav.save_owner_event(
            conn, sealer, uid="pg-merge-r3", title="改期标题",
            start_at=datetime(2026, 12, 9, 14, 0, tzinfo=JST),
            end_at=datetime(2026, 12, 9, 15, 0, tzinfo=JST),
            all_day=False,
            raw_ics=ov_only.replace("missing-master-r3", "pg-merge-r3"),
            source_kind="caldav", sync_target="auto", keep_row_fields=True,
        )
        assert merged_row["sync_state"] == "local_only"
        assert "RRULE:FREQ=WEEKLY;COUNT=4" in sealer.open(merged_row["raw_ics"])

    s = settings.model_copy(update={"dev_owner": True})
    owner_hdrs = {"Cf-Access-Authenticated-User-Email": "owner@example.com", "Origin": s.origin}
    with TestClient(server.build_app(s), client=("127.0.0.1", 5000)) as tc:
        r_fol = tc.patch(
            "/api/space/calendar/events",
            headers=owner_hdrs,
            json={
                "id": merged_row["id"],
                "scope": "following",
                "occurrence_start": "2026-12-15T01:00:00+00:00",
                "title": "拆分后续",
                "date": "2026-12-15",
                "all_day": False,
                "start_time": "16:00",
                "end_time": "17:00",
                "location": "",
                "description": "",
            },
        )
        assert r_fol.status_code == 200 and r_fol.json()["event"]["changed"] == 2
        new_id = r_fol.json()["event"]["id"]
    async with pool.acquire() as conn:
        fol_row = await conn.fetchrow("SELECT uid, raw_ics FROM calendar_events WHERE id=$1", new_id)
    assert fol_row is not None
    raw_plain = sealer.open(fol_row["raw_ics"])
    assert f"UID:{fol_row['uid']}" in raw_plain


def test_r4_rdate_period_with_tzid_preserves_timezone_on_expand_and_following_split():
    """Grok R3 P2（R4 收口）：带 TZID 的 RDATE;VALUE=PERIOD 在展开和 following 改期后均保持原时区，不再按会话时区算成错的 UTC。"""
    base = "\r\n".join([
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "BEGIN:VEVENT",
        "UID:r4-ny-period",
        "DTSTART;TZID=America/New_York:20261201T090000",
        "DTEND;TZID=America/New_York:20261201T100000",
        "SUMMARY:美东早会",
        "RRULE:FREQ=DAILY;COUNT=10",
        "RDATE;TZID=America/New_York;VALUE=PERIOD:20261202T090000/20261202T110000,20261206T090000/20261206T110000",
        "RDATE;TZID=America/New_York;VALUE=PERIOD:20261210T090000/PT2H",
        "END:VEVENT",
        "END:VCALENDAR",
        "",
    ])
    # 1) 读路径按 NY 展开：12-06 09:00-11:00 EST = 14:00Z-16:00Z
    res = ics_recurrence.parse_ics_resource(base)
    assert any(
        st.astimezone(timezone.utc) == datetime(2026, 12, 6, 14, 0, tzinfo=timezone.utc)
        and en.astimezone(timezone.utc) == datetime(2026, 12, 6, 16, 0, tzinfo=timezone.utc)
        for st, en in res.master.rdate_periods
    )

    # 2) scope='following' 从 12-05 提前 1 小时到 08:00 NY：旧串留 12-02，新串带 12-06 与 12-10（保留 TZID 与 PT2H），落到 13:00Z-15:00Z
    old_ics, new_ics = ics_recurrence.truncate_ics_following(
        base,
        datetime(2026, 12, 5, 9, 0, tzinfo=NY),
        new_event={
            "uid": "r4-ny-fol", "title": "美东早会",
            "start_at": datetime(2026, 12, 5, 8, 0, tzinfo=NY),
            "end_at": datetime(2026, 12, 5, 9, 0, tzinfo=NY),
            "all_day": False,
        },
    )
    assert old_ics is not None and new_ics is not None
    assert "20261202T090000/20261202T110000" in old_ics and "20261206T090000" not in old_ics
    assert "RDATE;TZID=America/New_York;VALUE=PERIOD:20261206T080000/20261206T100000" in new_ics
    assert "RDATE;TZID=America/New_York;VALUE=PERIOD:20261210T080000/PT2H" in new_ics
    new_res = ics_recurrence.parse_ics_resource(new_ics)
    assert any(
        st.astimezone(timezone.utc) == datetime(2026, 12, 6, 13, 0, tzinfo=timezone.utc)
        and en.astimezone(timezone.utc) == datetime(2026, 12, 6, 15, 0, tzinfo=timezone.utc)
        for st, en in new_res.master.rdate_periods
    )
    assert any(
        st.astimezone(timezone.utc) == datetime(2026, 12, 10, 13, 0, tzinfo=timezone.utc)
        and en.astimezone(timezone.utc) == datetime(2026, 12, 10, 15, 0, tzinfo=timezone.utc)
        for st, en in new_res.master.rdate_periods
    )




# ============================================================================
# W7 · 诚实可见反馈：展开不了时不再只写日志，降下来的那一行要带上结构化原因
# ============================================================================
def _raw_row(sealer: Any, rid: str, raw_ics: str, *, start: datetime | None = None) -> dict[str, Any]:
    return {
        "id": rid, "uid": rid, "event_id": rid, "account": "caldav", "calendar_id": "default", "seq": 1, "etag": '"e1"',
        "summary": sealer.seal(f"日程 {rid}"), "location": "", "description": "",
        "start_at": start or datetime(2026, 1, 1, 9, tzinfo=JST), "end_at": datetime(2026, 1, 1, 9, 30, tzinfo=JST), "all_day": False,
        "status": "confirmed", "source_kind": "caldav", "series_id": "", "series_rule": "", "raw_ics": sealer.seal(raw_ics),
        "sync_state": "synced", "organizer_self": True, "html_link": "", "attendees": "",
    }


def _dense_vevent(uid: str, rrule: str) -> str:
    return (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\n" + f"UID:{uid}\r\n"
        "DTSTART;TZID=Asia/Tokyo:20260101T090000\r\nDTEND;TZID=Asia/Tokyo:20260101T093000\r\nSUMMARY:密排\r\n"
        f"RRULE:{rrule}\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
    )


def test_w7_degraded_rows_carry_a_structured_reason_instead_of_only_a_log_line():
    """三类展开不了的情况各自带不同的原因；正常展开的行一个标记都没有。"""
    sealer = _sealer()
    year = 2 * 366
    dense = _dense_vevent("dense", "FREQ=DAILY;BYHOUR=9,12,15,18;BYMINUTE=0;BYSECOND=0")  # 每天 4 场，规则本身合法
    rows = [
        _raw_row(sealer, "unsupported", _dense_vevent("unsupported", "FREQ=HOURLY")),
        _raw_row(sealer, "corrupt", _dense_vevent("corrupt", "FREQ=DAILY").replace("20260101T090000", "NOT_A_DATE")),
        _raw_row(Sealer(new_key()), "other-key", _dense_vevent("other-key", "FREQ=DAILY;COUNT=5")),  # 别的钥匙封的：解不开
        _raw_row(sealer, "too-dense", dense),
        _raw_row(sealer, "fine", _dense_vevent("fine", "FREQ=WEEKLY;COUNT=4")),
    ]
    out = ics_recurrence.expand_calendar_rows_in_window(
        rows, sealer, datetime(2026, 1, 1, tzinfo=JST), datetime(2026, 1, 1, tzinfo=JST) + timedelta(days=year),
        tz_name="Asia/Tokyo",
    )
    by_id: dict[str, list[dict[str, Any]]] = {}
    for item in out:
        by_id.setdefault(item["id"], []).append(item)

    def reason(rid: str) -> dict[str, Any]:
        items = by_id[rid]
        assert len({(i.get("degraded") or {}).get("code") for i in items}) == 1, "同一条日程的标记必须一致"
        return items[0].get("degraded") or {}

    assert reason("unsupported") == {
        "code": "unsupported_rule", "reason_code": "recurrence_unsupported", "detail": "这条日程的重复规则暂时读不了，先按第一场显示", "raw": "",
    }
    assert reason("corrupt")["code"] == "corrupt_ics" and reason("corrupt")["reason_code"] == "recurrence_data_damaged"
    assert reason("other-key")["code"] == "corrupt_ics", "解不开密文和内容损坏是同一类：数据读不了"
    assert len(by_id["unsupported"]) == len(by_id["corrupt"]) == len(by_id["other-key"]) == 1, "读不了的只显示第一场"
    assert reason("fine") == {} and len(by_id["fine"]) == 4

    # 场次太多：不是退回只剩第一场，而是列出前 MAX_OCCURRENCES 场，每一场都标明后面还有
    assert len(by_id["too-dense"]) == ics_recurrence.MAX_OCCURRENCES
    assert {str(i["degraded"]["code"]) for i in by_id["too-dense"]} == {"window_limit"}
    starts = sorted(i["start_at"] for i in by_id["too-dense"])
    assert starts[0] == datetime(2026, 1, 1, 9, tzinfo=JST) and starts[-1].astimezone(JST).date() == date(2027, 5, 15)
    assert str(ics_recurrence.MAX_OCCURRENCES) in by_id["too-dense"][0]["degraded"]["detail"], "文案里的数字跟着实际上限走"


def test_w7_window_limit_is_not_raised_for_a_window_that_fits():
    """同一个窗口只要装得下就完整展开，不带任何标记；装不下才列出前 MAX_OCCURRENCES 场。"""
    sealer = _sealer()
    row = _raw_row(sealer, "dense", _dense_vevent("dense", "FREQ=DAILY;BYHOUR=9,12,15,18;BYMINUTE=0;BYSECOND=0"))
    fits = ics_recurrence.expand_calendar_rows_in_window(
        [row], sealer, datetime(2026, 1, 1, tzinfo=JST), datetime(2026, 2, 5, tzinfo=JST), tz_name="Asia/Tokyo",
    )
    assert len(fits) == 35 * 4 and not any("degraded" in i for i in fits)


def test_w7_caldav_window_match_survives_a_row_it_cannot_decrypt():
    """CalDAV 查询只回答「这个范围里有没有」：解不开密的行按原行的起止时间判，不能变成 500。"""
    sealer = _sealer()
    wrong_key = _raw_row(Sealer(new_key()), "locked", _dense_vevent("locked", "FREQ=DAILY;COUNT=5"))  # 别的钥匙封的
    in_range = ics_recurrence.row_matches_window(
        wrong_key, sealer, datetime(2026, 1, 1, tzinfo=JST), datetime(2026, 1, 2, tzinfo=JST), tz_name="Asia/Tokyo",
    )
    out_of_range = ics_recurrence.row_matches_window(
        wrong_key, sealer, datetime(2027, 1, 1, tzinfo=JST), datetime(2027, 1, 2, tzinfo=JST), tz_name="Asia/Tokyo",
    )
    assert in_range is True and out_of_range is False


def test_w7_serialize_event_row_passes_the_reason_through_untouched():
    """接口原样透传原因，不在序列化时另拼一套说法；没有原因的行不多出这个字段。"""
    sealer = _sealer()
    row = {**_raw_row(sealer, "x", _dense_vevent("x", "FREQ=HOURLY")), "is_recurring_raw": False}
    ev = calendar_hub.serialize_event_row({**row, "degraded": ics_recurrence.degrade_reason("unsupported_rule")}, sealer, JST)
    assert ev["degraded"] == ics_recurrence.degrade_reason("unsupported_rule")
    assert "degraded" not in calendar_hub.serialize_event_row(row, sealer, JST)


def test_w7_override_pointing_outside_the_series_is_still_shown():
    """已知的边界选择（W7 与 icalendar + dateutil 交叉验证时确认）。

    例外块的 RECURRENCE-ID 指向系列里并不存在的场次（真实客户端因时区错位会发出这种数据）时，
    标准 Python 库会忽略那个例外块；箱庭照样把它显示出来——宁可多显示一场，也不悄悄弄丢一场日程。
    这里把这个选择固定下来：它是有意的，不是没人知道的副作用。要改这个行为，先改这条测试。
    """
    ics = (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:odd\r\nDTSTART;TZID=Asia/Tokyo:20261201T100000\r\n"
        "DTEND;TZID=Asia/Tokyo:20261201T110000\r\nSUMMARY:每周一例会\r\nRRULE:FREQ=WEEKLY;COUNT=4\r\nEND:VEVENT\r\n"
        # 12-25 是周五，不在「每周一」的系列里
        "BEGIN:VEVENT\r\nUID:odd\r\nRECURRENCE-ID;TZID=Asia/Tokyo:20261225T100000\r\nDTSTART;TZID=Asia/Tokyo:20261225T150000\r\n"
        "DTEND;TZID=Asia/Tokyo:20261225T160000\r\nSUMMARY:每周一例会（错位）\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
    )
    res = ics_recurrence.parse_ics_resource(ics, tz_name="Asia/Tokyo")
    occs = ics_recurrence.expand_resource_window(res, datetime(2026, 12, 1, tzinfo=JST), datetime(2027, 1, 1, tzinfo=JST), display_tz=JST)
    # 系列自己的 4 场周一照常显示
    assert [o.start_at.strftime("%m-%d %H:%M") for o in occs if not o.is_override] == ["12-01 10:00", "12-08 10:00", "12-15 10:00", "12-22 10:00"]
    # 那个无处安放的例外块也显示出来，带着它自己的时间
    stray = [o for o in occs if o.is_override]
    assert len(stray) == 1 and stray[0].start_at.strftime("%m-%d %H:%M") == "12-25 15:00" and stray[0].title == "每周一例会（错位）"
