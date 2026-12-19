"""长期免疫属性测试：财务去重与周期推进、屏幕时长守恒与跨日窗口不变性、别名与时间区间。"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from hypothesis import given, strategies as st

from hakoniwa import domains, finance, screen_time

JST = ZoneInfo("Asia/Tokyo")


@given(
    kind_unit_pair=st.sampled_from([
        ("睡眠", "min", "小时"),
        ("睡眠", "分钟", "小时"),
        ("睡眠", "s", "小时"),
        ("体重", "g", "kg"),
        ("运动", "s", "分钟"),
        ("运动", "hr", "分钟"),
    ]),
    value=st.decimals(min_value=Decimal("1"), max_value=Decimal("5000"), places=2, allow_nan=False, allow_infinity=False),
)
def test_health_combine_day_manual_and_import_unit_parity(kind_unit_pair, value):
    """不变量（规范 4 / E1）：同一物理量不管以手记还是导入记录，combine_day 换算后的数值和单位完全一致。"""
    kind, raw_unit, _expected = kind_unit_pair
    mv, mu = domains.combine_day(kind, [{"source": "manual", "value": value, "unit": raw_unit}])
    iv, iu = domains.combine_day(kind, [{"source": domains.IMPORT_SOURCE, "value": value, "unit": raw_unit}])
    assert mu == iu and abs(mv - iv) <= Decimal("0.01")


@given(
    today_=st.dates(min_value=date(2020, 1, 1), max_value=date(2035, 12, 31)),
    bday=st.sampled_from(["01-01", "02-28", "02-29", "06-15", "12-31", "2000-02-29"]),
)
def test_next_birthday_always_finds_future_date_including_leap_day(today_, bday):
    """不变量：合法生日（含 02-29 闰日）在任意年份都必须算出 >= today_ 的下一次生日日期，永不返回 None。"""
    nxt = domains._next_birthday(bday, today_)
    assert nxt is not None and nxt >= today_


@given(
    kind=st.sampled_from(["睡眠", "体重", "距离", "运动", "步数", "心率"]),
    unit=st.sampled_from(["", "min", "分钟", "小时", "hr", "s", "g", "kg", "m", "km", "步", "bpm"]),
    val=st.decimals(min_value=Decimal("0"), max_value=Decimal("10000"), places=2, allow_nan=False, allow_infinity=False),
)
def test_normalize_health_unit_idempotent(kind, unit, val):
    u1, v1 = domains.normalize_health_unit(kind, unit, val)
    u2, v2 = domains.normalize_health_unit(kind, u1, v1)
    assert u1 == u2 and abs(v1 - v2) <= Decimal("0.01")


@given(
    names=st.lists(
        st.text(
            alphabet=st.characters(blacklist_categories=("Cc", "Cs"), blacklist_characters=",，、;；\n\r"),
            min_size=1,
            max_size=12,
        ).filter(lambda s: bool(s.strip())),
        min_size=1,
        max_size=8,
    )
)
def test_person_aka_roundtrip_and_membership(names):
    joined = domains.join_aka(names)
    for n in names:
        assert domains.aka_has(joined, n)


@given(
    intervals=st.lists(st.tuples(st.integers(0, 1440), st.integers(0, 1440)), max_size=20),
    perm_seed=st.randoms(use_true_random=False),
)
def test_union_time_intervals_order_invariance_and_disjoint(intervals, perm_seed):
    base = datetime(2026, 6, 1, 0, 0, tzinfo=JST)
    dt_ivs = [(base + timedelta(minutes=min(a, b)), base + timedelta(minutes=max(a, b))) for a, b in intervals]
    shuffled = list(dt_ivs)
    perm_seed.shuffle(shuffled)
    u1 = domains._union_time_intervals(dt_ivs)
    u2 = domains._union_time_intervals(shuffled)
    assert u1 == u2
    for i, (s, e) in enumerate(u1):
        assert s < e
        if i > 0:
            assert u1[i - 1][1] < s


@given(
    start_d=st.dates(min_value=date(2024, 1, 1), max_value=date(2027, 12, 31)),
    period=st.sampled_from(["weekly", "monthly", "quarterly", "yearly"]),
    anchor_day=st.integers(min_value=1, max_value=31),
)
def test_finance_advance_period_monotonic_and_compositional(start_d, period, anchor_day):
    d1 = finance.advance_period_date(start_d, period, steps=1, anchor_day=anchor_day)
    d2_step = finance.advance_period_date(d1, period, steps=1, anchor_day=anchor_day)
    d2_direct = finance.advance_period_date(start_d, period, steps=2, anchor_day=anchor_day)
    assert d1 > start_d and d2_step > d1 and d2_step == d2_direct


@given(
    prefix=st.sampled_from(["東京", "日本", "新宿", "渋谷", "株式会社", "有限会社", "秋葉原", "大阪"]),
    suffix_a=st.sampled_from(["電力", "郵便", "咖啡", "書店", "病院", "銀行"]),
    suffix_b=st.sampled_from(["ガス", "交通", "拉麺", "薬局", "美術館", "酒店"]),
)
def test_finance_same_merchant_does_not_false_merge_shared_cjk_prefix(prefix, suffix_a, suffix_b):
    assert finance._same_merchant_name(prefix + suffix_a, prefix + suffix_b) is False


@given(
    active_mins=st.floats(min_value=1.0, max_value=55.0, allow_nan=False, allow_infinity=False),
    app_mins=st.lists(
        st.tuples(
            st.sampled_from(["Safari", "WeChat", "Music", "Terminal"]),
            st.floats(min_value=1.0, max_value=40.0, allow_nan=False, allow_infinity=False),
        ),
        min_size=1,
        max_size=5,
    ),
)
def test_screen_time_by_hour_app_sum_never_exceeds_hour_minutes(active_mins, app_mins):
    ws = datetime(2026, 6, 1, 14, 0, tzinfo=JST)
    h = screen_time._by_hour([(ws, "dev1", "mac", active_mins, app_mins)], JST, screen_time.MAC)[ws]
    assert 0.0 <= h.minutes <= 60.0 + 1e-6
    assert sum(h.apps.values()) <= h.minutes + 0.05


@given(gap_hours=st.integers(1, 5), live_minutes=st.integers(5, 50))
def test_screen_time_combine_window_invariance(gap_hours, live_minutes):
    day0 = datetime(2026, 6, 2, 0, 0, tzinfo=JST)
    day1 = day0 + timedelta(days=1)
    prev_day = day0 - timedelta(days=1)
    sync_ts = day0 - timedelta(hours=1)
    live_ts = day0 + timedelta(hours=gap_hours)
    synced_until = live_ts + timedelta(hours=1)
    synced_records = [({"window_start": sync_ts.isoformat(), "active_seconds": 1200, "device": "iphone"}, sync_ts)]
    live_payloads = [{"window_start": live_ts.isoformat(), "active_seconds": live_minutes * 60, "host": "iphone"}]
    _, p1 = screen_time.combine([], synced_records, live_payloads, start=day0, end=day1, tz=JST, synced_until=synced_until)
    _, p2 = screen_time.combine([], synced_records, live_payloads, start=prev_day, end=day1, tz=JST, synced_until=synced_until)
    assert (live_ts in p1) == (live_ts in p2)
