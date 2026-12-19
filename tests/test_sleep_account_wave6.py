"""Wave 6 的 8 晚对抗样例，外加说不清的两晚，和 28 天拆夜基线。

夜间有效睡眠、午睡、未分期卧床必须分栏。拆夜进基线。残片和纯卧床不画成缺觉。
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from hakoniwa import domains, life_state_math

TZ = ZoneInfo("Asia/Tokyo")


def _at(day: date, hour: int, minute: int = 0) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=TZ)


def _seg(day: date, hour: int, minute: int, hours: float, kind: str):
    start = _at(day, hour, minute)
    return (start, start + timedelta(hours=hours), kind)


def _account(segments, day: date):
    episodes = domains.merge_sleep_episodes(list(segments), TZ, include_in_bed=True)
    feat, canon = life_state_math.classify_day_sleep(episodes, day, TZ)
    presented = life_state_math.present_sleep(feat)
    return feat, presented, canon


def test_eight_known_nights_keep_their_columns():
    day = date(2026, 12, 3)
    prev = day - timedelta(days=1)

    clean, clean_view, _ = _account((_seg(prev, 23, 30, 7.5, "睡眠"),), day)
    assert clean["completeness"] == "complete"
    assert clean["night_effective_hours"] == 7.5
    assert clean["nap_hours"] == 0
    assert clean["unstaged_in_bed_hours"] == 0
    assert clean_view["measured"] is True and clean_view["pct"] == 100

    overlap, overlap_view, _ = _account(
        (
            (_at(prev, 23, 0), _at(day, 7, 30), "卧床时间"),
            (_at(prev, 23, 20), _at(day, 7, 10), "睡眠"),
        ),
        day,
    )
    assert overlap["night_effective_hours"] == 7.83
    assert overlap["unstaged_in_bed_hours"] == 0
    assert overlap["raw_total_hours"] == 7.83
    assert overlap_view["pct"] == 100

    nap, nap_view, _ = _account(
        (_seg(day, 1, 0, 4.5, "睡眠"), _seg(day, 14, 0, 2.0, "睡眠")),
        day,
    )
    assert nap["night_effective_hours"] == 4.5
    assert nap["nap_hours"] == 2.0
    assert nap["hours"] == 4.5
    assert nap_view["measured"] is True and nap_view["pct"] == 60
    assert nap_view["breakdown"]["nap_hours"] == 2.0

    touch, touch_view, _ = _account(
        (
            (_at(prev, 23, 0), _at(day, 2, 0), "卧床时间"),
            (_at(day, 2, 0), _at(day, 7, 0), "睡眠"),
        ),
        day,
    )
    assert touch["night_effective_hours"] == 5.0
    assert touch["unstaged_in_bed_hours"] == 3.0
    assert touch["completeness"] == "mixed_with_in_bed"
    assert touch["raw_total_hours"] == 8.0
    assert touch_view["measured"] is True and touch_view["pct"] == 67

    gap, _, _ = _account(
        (
            (_at(prev, 23, 0), _at(day, 1, 0), "卧床时间"),
            (_at(day, 3, 30), _at(day, 8, 0), "睡眠"),
        ),
        day,
    )
    assert gap["night_effective_hours"] == 4.5
    assert gap["unstaged_in_bed_hours"] == 2.0
    assert gap["completeness"] == "mixed_with_in_bed"

    only_bed, bed_view, _ = _account((_seg(prev, 23, 30, 7.5, "卧床时间"),), day)
    assert only_bed["completeness"] == "in_bed_only"
    assert only_bed["hours"] is None
    assert only_bed["night_effective_hours"] is None
    assert only_bed["unstaged_in_bed_hours"] == 7.5
    assert only_bed["state"] != "fresh"
    assert bed_view["measured"] is False and bed_view["pct"] == 0
    assert "卧床" in bed_view["value_display"]

    short_split, short_view, _ = _account(
        (_seg(prev, 23, 0, 3.0, "睡眠"), _seg(day, 5, 0, 3.0, "睡眠")),
        day,
    )
    assert short_split["night_effective_hours"] == 6.0
    assert short_split["completeness"] == "split_night"
    assert short_split["is_partial"] is False and short_split["state"] == "fresh"
    assert short_view["pct"] == 80

    long_split, long_view, _ = _account(
        (_seg(prev, 22, 0, 4.0, "睡眠"), _seg(day, 5, 0, 4.0, "睡眠")),
        day,
    )
    assert long_split["night_effective_hours"] == 8.0
    assert long_split["completeness"] == "split_night"
    assert long_split["is_partial"] is False
    assert long_view["pct"] == 100


def test_short_fragment_and_return_to_bed_stay_unresolved():
    day = date(2026, 12, 3)
    prev = day - timedelta(days=1)

    short, short_view, _ = _account((_seg(day, 3, 0, 2.4, "睡眠"),), day)
    assert short["completeness"] == "fragment_or_unworn"
    assert short["night_effective_hours"] == 2.4
    assert short["is_partial"] is True
    assert short_view["measured"] is False and short_view["pct"] == 0
    assert "2.4" in short_view["value_display"]

    returned, returned_view, _ = _account(
        (_seg(prev, 23, 0, 4.0, "睡眠"), _seg(day, 6, 0, 2.5, "卧床时间")),
        day,
    )
    assert returned["night_effective_hours"] == 4.0
    assert returned["unstaged_in_bed_hours"] == 2.5
    assert returned["completeness"] == "mixed_with_in_bed"
    assert returned["raw_total_hours"] == 6.5
    assert returned_view["pct"] == 53


def test_evening_segment_is_not_pulled_into_the_morning_span():
    day = date(2026, 11, 21)
    segs = [
        {"start": datetime(2026, 11, 21, 1, 31, tzinfo=TZ), "end": datetime(2026, 11, 21, 7, 15, tzinfo=TZ), "asleep_hours": 5.73, "wake_date": day},
        {"start": datetime(2026, 11, 21, 19, 30, tzinfo=TZ), "end": datetime(2026, 11, 21, 22, 6, tzinfo=TZ), "asleep_hours": 2.6, "wake_date": day},
    ]
    feat, canon = life_state_math.classify_day_sleep(segs, day, TZ)
    assert feat["hours"] == 5.73
    assert feat["bedtime_clock"] == "01:31"
    assert feat["wake_clock"] == "07:15"
    assert any(ep["kind"] == "sleep_extra" for ep in canon)


def test_split_nights_enter_the_28_day_median():
    start = date(2026, 10, 1)
    priors = []
    for i in range(28):
        day = start + timedelta(days=i)
        prev = day - timedelta(days=1)
        if i < 16:
            segments = (_seg(prev, 23, 0, 3.0, "睡眠"), _seg(day, 5, 0, 3.0, "睡眠"))
        else:
            segments = (_seg(prev, 23, 30, 7.5, "睡眠"),)
        feat, _, _ = _account(segments, day)
        priors.append({"sleep": feat, "metrics": {}})
    current = {"sleep": {"state": "fresh", "is_partial": False, "hours": 7.5, "bedtime_min": -30, "wake_min": 450}, "metrics": {}}
    packed = life_state_math.compute_personal_baseline(priors, current)
    assert packed["sleep_hours"]["sample_days"] == 28
    assert packed["sleep_hours"]["median"] == 6.0

    # 残片和纯卧床仍然不进基线
    fragment, _, _ = _account((_seg(date(2026, 12, 1), 3, 0, 2.4, "睡眠"),), date(2026, 12, 1))
    in_bed, _, _ = _account((_seg(date(2026, 11, 30), 23, 30, 7.5, "卧床时间"),), date(2026, 12, 1))
    held_out = life_state_math.compute_personal_baseline(
        priors + [{"sleep": fragment, "metrics": {}}, {"sleep": in_bed, "metrics": {}}],
        current,
    )
    assert held_out["sleep_hours"]["sample_days"] == 28
    assert held_out["sleep_hours"]["median"] == 6.0
