"""第五/六阶段隐式不变量与业务契约回归测试。

验证强度标注：
- [Bounded] 有限边界与反例回归测试（精确复现研究报告中的具体反例）
- [PBT] Hypothesis 属性测试（在随机输入空间上检验通用不变量）
注：本文件不含“全程序数学形式化证明”，仅提供持续执行的回归与属性护栏。
"""

from __future__ import annotations

import inspect
import math
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
from hypothesis import given, strategies as st

from hakoniwa import (
    clock,
    domains,
    events,
    finance,
    footprint,
    fx,
    gcal_shadow,
    ics_recurrence,
    interrupt_bandit,
    life_state_math,
    map_match,
    music_lyrics_match,
    pack_fit,
    passkeys,
    screen_time,
    seal,
)


# ── [Bounded] A8 / B2 / B3 / B4 / C-25 ────────────────────────────────────────


def test_a8_passkeys_require_user_verification_in_source():
    """[Bounded] A8：注册与登录验签均显式强制 require_user_verification=True。"""
    src = inspect.getsource(passkeys.Passkeys)
    assert src.count("require_user_verification=True") >= 2


def test_b2_sealer_rejects_invalid_non_empty_key():
    """[Bounded] B2：非空但解码为空或非合法 32 字节 base64 的密钥必须报错，不得静默降级明文。"""
    for bad in ("====", "not-base64!!!", "AAAA"):
        with pytest.raises(seal.SealError):
            seal.Sealer(bad)


def test_b3_normalize_search_terms_preserves_cjk_under_ascii_flood():
    """[Bounded] B3：大量前置 ASCII 词不能饿死后续 CJK 检索词。"""
    prefix = " ".join(f"headerword{i}" for i in range(320))
    toks = seal.normalize_search_terms(f"{prefix} 东京医院复查记录", max_tokens=64)
    assert len(toks) <= 64
    assert "东京" in toks and "医院" in toks


def test_b4_pack_fit_never_bloats_and_counts_slimmed_overhead():
    """[Bounded] B4：pack_fit 计入 slimmed 开销，且不会接受把总长撑大的瘦身步。"""
    pack = {"a": "x" * 30, "b": "y" * 10}

    def _bloat_step(p: dict) -> str:
        p["b"] = "y" * 8
        return "这是一个非常非常非常长、比删掉两个字节还长很多的瘦身说明文案"

    orig_len = pack_fit.tight_len(pack)
    out = pack_fit.fit(pack, budget=orig_len - 5, steps=[_bloat_step], droppable=[("b", "去别处读很长很长的一句话")])
    assert pack_fit.tight_len(out) <= orig_len
    assert "slimmed" not in out


def test_c25_events_env_defaults_to_clock_today():
    """[Bounded] C-25：events.Env.today_fn 默认使用 clock.today 而非裸 date.today。"""
    assert events.Env.__dataclass_fields__["today_fn"].default is clock.today


# ── [Bounded] D1-D7 / D9 日历、夏令时与屏幕时长 ────────────────────────────────


def test_d1_to_d6_ics_recurrence_boundaries():
    """[Bounded] D1-D6：ICS 展开边界、BYMONTH/BYDAY/BYSETPOS、RDATE PERIOD 排除与 DST 时长保持。"""
    tz = ZoneInfo("America/New_York")
    # D1/D2: YEARLY;BYMONTH 保留起始日号（15 日；DTSTART 为第 1 次，3 月 15 日为第 2 次）
    ics_ym = (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:ym1\r\nSUMMARY:Anniv\r\n"
        "DTSTART;TZID=America/New_York:20260115T090000\r\n"
        "DTEND;TZID=America/New_York:20260115T100000\r\n"
        "RRULE:FREQ=YEARLY;BYMONTH=3;COUNT=2\r\n"
        "END:VEVENT\r\nEND:VCALENDAR\r\n"
    )
    evs = ics_recurrence.expand_resource_window(
        ics_recurrence.parse_ics_resource(ics_ym),
        datetime(2026, 1, 1, tzinfo=tz),
        datetime(2028, 1, 1, tzinfo=tz),
        display_tz=tz,
    )
    assert [(e.start_at.month, e.start_at.day) for e in evs] == [(1, 15), (3, 15)]

    # D3: WEEKLY;BYDAY=MO,WE,FR;BYSETPOS=2（DTSTART 为周三）全周 7 天集合选出周三而非周五
    ics_wpos = (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:wpos1\r\nSUMMARY:MidWeek\r\n"
        "DTSTART;TZID=America/New_York:20260107T090000\r\n"
        "DTEND;TZID=America/New_York:20260107T100000\r\n"
        "RRULE:FREQ=WEEKLY;BYDAY=MO,WE,FR;BYSETPOS=2;COUNT=2\r\n"
        "END:VEVENT\r\nEND:VCALENDAR\r\n"
    )
    evs_wpos = ics_recurrence.expand_resource_window(
        ics_recurrence.parse_ics_resource(ics_wpos),
        datetime(2026, 1, 1, tzinfo=tz),
        datetime(2026, 1, 31, tzinfo=tz),
        display_tz=tz,
    )
    assert [e.start_at.date() for e in evs_wpos] == [date(2026, 1, 7), date(2026, 1, 14)]

    # D3: YEARLY;BYMONTH;BYDAY 按月内第 N 个星期几（而非年内第 N 个）
    ics_ymb = (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:ymb1\r\nSUMMARY:Thanksgiving\r\n"
        "DTSTART;TZID=America/New_York:20261126T100000\r\n"
        "DTEND;TZID=America/New_York:20261126T110000\r\n"
        "RRULE:FREQ=YEARLY;BYMONTH=11;BYDAY=4TH;COUNT=1\r\n"
        "END:VEVENT\r\nEND:VCALENDAR\r\n"
    )
    evs_ymb = ics_recurrence.expand_resource_window(
        ics_recurrence.parse_ics_resource(ics_ymb),
        datetime(2026, 11, 1, tzinfo=tz),
        datetime(2026, 12, 1, tzinfo=tz),
        display_tz=tz,
    )
    assert len(evs_ymb) == 1 and evs_ymb[0].start_at.date() == date(2026, 11, 26)

    # D5: RDATE;VALUE=PERIOD 必须受 EXDATE 排除
    ics_rdate = (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:rd1\r\nSUMMARY:Period\r\n"
        "DTSTART:20260601T090000Z\r\nDTEND:20260601T100000Z\r\n"
        "RDATE;VALUE=PERIOD:20260602T090000Z/PT1H\r\n"
        "EXDATE:20260602T090000Z\r\n"
        "END:VEVENT\r\nEND:VCALENDAR\r\n"
    )
    evs_rd = ics_recurrence.expand_resource_window(
        ics_recurrence.parse_ics_resource(ics_rdate),
        datetime(2026, 6, 1, tzinfo=timezone.utc),
        datetime(2026, 6, 5, tzinfo=timezone.utc),
        display_tz=timezone.utc,
    )
    assert [e.start_at.date() for e in evs_rd] == [date(2026, 6, 1)]

    # D6: 跨春季夏令时（2026-03-08 02:00 跳到 03:00）保持 2 小时真实 UTC 时长
    ics_dst = (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:dst1\r\nSUMMARY:NightShift\r\n"
        "DTSTART;TZID=America/New_York:20260308T010000\r\n"
        "DTEND;TZID=America/New_York:20260308T040000\r\n"
        "RRULE:FREQ=DAILY;COUNT=2\r\n"
        "END:VEVENT\r\nEND:VCALENDAR\r\n"
    )
    evs_dst = ics_recurrence.expand_resource_window(
        ics_recurrence.parse_ics_resource(ics_dst),
        datetime(2026, 3, 7, tzinfo=tz),
        datetime(2026, 3, 11, tzinfo=tz),
        display_tz=tz,
    )
    durs = [(e.end_at.astimezone(timezone.utc) - e.start_at.astimezone(timezone.utc)) for e in evs_dst]
    assert durs == [timedelta(hours=2), timedelta(hours=2)]

    # D6b: 25 小时回拨日（2026-11-01 America/New_York）全天事件在末段 [23:00, 次日 00:00) 仍命中
    ics_allday_fb = (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:adfb1\r\nSUMMARY:FallBackAllDay\r\n"
        "DTSTART;VALUE=DATE:20261101\r\nDTEND;VALUE=DATE:20261102\r\n"
        "RRULE:FREQ=DAILY;COUNT=2\r\n"
        "END:VEVENT\r\nEND:VCALENDAR\r\n"
    )
    evs_adfb = ics_recurrence.expand_resource_window(
        ics_recurrence.parse_ics_resource(ics_allday_fb),
        datetime(2026, 11, 1, 23, 0, tzinfo=tz),
        datetime(2026, 11, 2, 0, 0, tzinfo=tz),
        display_tz=tz,
    )
    assert len(evs_adfb) == 1 and evs_adfb[0].start_at.date() == date(2026, 11, 1)


def test_d7_gcal_shadow_preserves_dst_fallback_fold1():
    """[Bounded] D7：单次事件 fold=1 输出一致 UTC（带 Z），重复主事件保留 TZID 防跨季壁钟漂移。"""
    single_ics = gcal_shadow.master_to_ics(
        {
            "id": "s1",
            "summary": "OneOff",
            "start": {"dateTime": "2026-11-01T01:30:00-05:00", "timeZone": "America/New_York"},
            "end": {"dateTime": "2026-11-01T02:30:00-05:00", "timeZone": "America/New_York"},
        },
        [],
    )
    assert "DTSTART:20261101T063000Z" in single_ics and "DTEND:20261101T073000Z" in single_ics

    recurring_ics = gcal_shadow.master_to_ics(
        {
            "id": "r1",
            "summary": "Weekly",
            "start": {"dateTime": "2026-11-01T01:30:00-05:00", "timeZone": "America/New_York"},
            "end": {"dateTime": "2026-11-01T02:30:00-05:00", "timeZone": "America/New_York"},
            "recurrence": ["RRULE:FREQ=WEEKLY"],
        },
        [],
    )
    assert "DTSTART;TZID=America/New_York:20261101T013000" in recurring_ics
    tz = ZoneInfo("America/New_York")
    evs = ics_recurrence.expand_resource_window(
        ics_recurrence.parse_ics_resource(recurring_ics),
        datetime(2027, 3, 20, tzinfo=tz),
        datetime(2027, 3, 23, tzinfo=tz),
        display_tz=tz,
    )
    assert len(evs) == 1 and (evs[0].start_at.hour, evs[0].start_at.minute) == (1, 30)


def test_d9_screen_time_rounding_cap_and_dst_fold_separation():
    """[Bounded] D9：多应用四舍五入后总和不超 60.0；夏令时回拨 fold=0 与 fold=1 桶互不覆盖。"""
    tz = ZoneInfo("America/New_York")
    t0 = datetime(2026, 11, 1, 1, 0, tzinfo=tz, fold=0)
    t1 = datetime(2026, 11, 1, 1, 0, tzinfo=tz, fold=1)
    apps14 = [(f"app{i}", 10.0) for i in range(14)]
    hours = screen_time._by_hour(
        [
            (t0, "mac", "h1", 60.0, apps14),
            (t1, "mac", "h1", 30.0, [("Safari", 30.0)]),
        ],
        tz,
        "aw",
    )
    assert len(hours) == 2
    for hr in hours.values():
        assert round(sum(hr.apps.values()), 2) <= hr.minutes <= 60.0


# ── [Bounded] E2 / E3 / E4 / E5 / E7 / E8 / E10 领域算法 ─────────────────────


def test_e2_e3_e4_e5_e7_e8_e10_domain_contracts():
    """[Bounded] 睡眠午睡归属、稳健基线、eBay 负额与账本主、FX 精度、Bandit NaN、深圳坐标与歌词冲突。"""
    # E2: 前晚 19:30 开始的 1.5h 睡眠片段属于夜间主睡而非次日午睡
    jst = ZoneInfo("Asia/Tokyo")
    ep = {
        "start": datetime(2026, 12, 4, 19, 30, tzinfo=jst),
        "end": datetime(2026, 12, 4, 21, 0, tzinfo=jst),
        "wake_date": date(2026, 12, 5),
        "asleep_hours": 1.5,
        "source": "asleep",
    }
    acc = domains.account_sleep_episodes([ep], date(2026, 12, 5), tz=jst)
    assert acc["nap_hours"] == 0.0 and acc["night_effective_hours"] == pytest.approx(1.5)

    # E3: NaN 过滤、min_days=1 不崩溃、空 sleep_schedule 返回 insufficient_evidence
    base = life_state_math.robust_metric_baseline([float("nan"), 7.5], float("inf"), unit="h", min_days=1)
    assert base["status"] == "ready" and base["median"] == 7.5 and base["current"] is None
    goal = life_state_math.evaluate_habit_goal(
        {"kind": "sleep_schedule"},
        {"sleep": {"precision": "minute", "is_partial": False, "hours": 7.5}},
        {},
    )
    assert goal["status"] == "insufficient_evidence"

    # E4: eBay `$-10.00` 判为支出，且非手动账本 owner 与 BOOK_OWNER[book] 一致
    csv_text = "Order number,Transaction creation date,Net amount,Transaction currency,Item title\nORD-1,2026-12-01,$-10.00,USD,Fee\n"
    src, rows = finance.parse_csv(csv_text, default_owner="个人")
    assert src == "ebay" and len(rows) == 1
    assert rows[0]["direction"] == "支出" and rows[0]["owner"] == finance.BOOK_OWNER[rows[0]["book"]]

    # E5: 极小正汇率保留非零、ordered_bag 先合并再舍入、fold_to_jpy 拒绝 NaN
    q = fx._parse({"date": "2026-12-05", "rates": {"JPY": 160.0, "VND": 50000000.0}}, datetime.now(timezone.utc))
    assert q.rates_to_jpy["VND"] > 0
    assert fx.ordered_bag({"usd": 1.004, "USD": 1.004}) == {"USD": 2.01}
    assert fx.fold_to_jpy({"USD": float("nan")}, q) is None

    # E7: Bandit 忽略 NaN 奖励，不误钳位为 1.0
    st0 = interrupt_bandit._fresh_state()
    b_before = list(st0["b"])
    interrupt_bandit._apply_update(st0, [1.0] * interrupt_bandit.DIM, float("nan"))
    assert st0["n"] == 0 and st0["b"] == b_before

    # E8: 深圳在大陆内、香港在大陆外；非有限距离/耗时不崩溃；map_match cap=1 与末端驻留时间
    assert footprint._in_china_mainland(22.5431, 114.0579) is True
    assert footprint._in_china_mainland(22.28, 114.16) is False
    rich = footprint._rich("a.json", {"distanceMeters": float("inf"), "movingSeconds": float("nan")}, jst)
    assert rich["distance_m"] == 0.0 and rich["moving_s"] == 0
    assert len(map_match._downsample([(0.0, 0.0), (1.0, 1.0)], 1)) == 1
    pts = [
        [35.0, 139.0, 1000, 1.2],
        [35.001, 139.0, 1060, 1.0],
        [35.001, 139.0, 1300, 0.0],
    ]
    interp = map_match._interpolate_along_arc([[139.0, 35.0], [139.0, 35.001]], pts)
    assert interp[-1][2] == 1300

    # E10: Undercover 不误判翻唱；version_conflict 满足对称性
    assert not music_lyrics_match.COVERISH_RE.search("Undercover")
    assert music_lyrics_match.COVERISH_RE.search("My Song (Cover)")
    assert music_lyrics_match.version_conflict("Song (Remix)", "Song") is True
    assert music_lyrics_match.version_conflict("Song", "Song (Remix)") is True


# ── [PBT] Hypothesis 属性测试 ─────────────────────────────────────────────────


@given(
    n_ascii=st.integers(min_value=1, max_value=120),
    cjk=st.text(alphabet="东京上海医院散步咖啡日记音乐", min_size=2, max_size=20),
    max_tok=st.integers(min_value=8, max_value=64),
)
def test_pbt_normalize_search_terms_quota(n_ascii: int, cjk: str, max_tok: int):
    """[PBT] B3 属性：任意长度 ASCII 前缀 + CJK 文本，总词数不超上限且 CJK 词不饿死。"""
    text = " ".join(f"tok{i:03d}" for i in range(n_ascii)) + " " + cjk
    toks = seal.normalize_search_terms(text, max_tokens=max_tok)
    assert len(toks) <= max_tok
    assert any(ord(ch) >= 0x4E00 for t in toks for ch in t)


@given(
    apps=st.lists(
        st.tuples(st.text(alphabet="abcdef", min_size=1, max_size=4), st.floats(min_value=0.1, max_value=60.0)),
        min_size=1,
        max_size=20,
    )
)
def test_pbt_screen_time_apps_never_exceed_cap(apps: list[tuple[str, float]]):
    """[PBT] D9 属性：任意应用时长组合经 _by_hour 归一化后，总和严格不超过小时上限。"""
    tz = timezone.utc
    ws = datetime(2026, 12, 5, 10, 0, tzinfo=tz)
    hours = screen_time._by_hour([(ws, "mac", "h1", 60.0, apps)], tz, "aw")
    hr = next(iter(hours.values()))
    assert round(sum(hr.apps.values()), 2) <= hr.minutes <= 60.0


@given(
    t1=st.sampled_from(["Song", "Song (Remix)", "Song (Instrumental)", "Song TV Size", "Song Acoustic"]),
    t2=st.sampled_from(["Song", "Song (Remix)", "Song (Instrumental)", "Song TV Size", "Song Acoustic"]),
)
def test_pbt_version_conflict_symmetric(t1: str, t2: str):
    """[PBT] E10 属性：version_conflict 对任意曲目对严格对称。"""
    assert music_lyrics_match.version_conflict(t1, t2) == music_lyrics_match.version_conflict(t2, t1)
