"""复盘 24h 完整复原纯计算与后端集成测试。

覆盖：
1. 睡眠窗口定位：显式 sleep_window 备注、手表睡眠时长与晨间起床活跃时刻对齐、凌晨 04:00 后晚睡（如 05:30–12:30）定位；
2. 诚实未同步态：无手表睡眠且屏幕数据未同步时，绝不将静默段伪造为睡眠，如实标为 unsynced；
3. 96 格 15m 双屏全景切片与 8～14 段连续时间块账本：同格双屏并行保留、短间隙平滑吸收、录音与交付内嵌挂载；
4. connectors.parse_apple_health 提取 sleepStart/sleepEnd 时间窗备注。
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from hakoniwa import connectors, review_day24

JST = ZoneInfo("Asia/Tokyo")


def test_parse_apple_health_extracts_sleep_window_into_note():
    payload = {
        "data": {
            "metrics": [
                {
                    "name": "sleep_analysis",
                    "units": "hr",
                    "data": [
                        {
                            "id": "slp-1",
                            "date": "2026-11-14 00:00:00 +0900",
                            "totalSleep": 6.5,
                            "sleepStart": "2026-11-14 03:30:00 +0900",
                            "sleepEnd": "2026-11-14 10:00:00 +0900",
                        }
                    ],
                }
            ]
        }
    }
    samples = connectors.parse_apple_health(payload, date(2026, 11, 14))
    assert len(samples) == 1
    assert samples[0]["kind"] == "睡眠"
    win = review_day24.parse_sleep_window_note(samples[0]["note"], JST)
    assert win == (
        datetime(2026, 11, 14, 3, 30, tzinfo=JST),
        datetime(2026, 11, 14, 10, 0, tzinfo=JST),
    )


def test_sleep_alignment_supports_late_night_and_never_fakes_sleep_without_record():
    win_lo = datetime(2026, 11, 14, 0, 0, tzinfo=JST)
    win_hi = datetime(2026, 11, 15, 0, 0, tzinfo=JST)
    now_loc = datetime(2026, 11, 14, 21, 0, tzinfo=JST)

    # 场景 A：熬夜写代码到 05:30，随后静默到 12:30 醒来开手机，已记真实睡眠汇总 7.0h -> 落在 05:30–12:30
    active = [
        (datetime(2026, 11, 14, 0, 0, tzinfo=JST), datetime(2026, 11, 14, 5, 30, tzinfo=JST)),
        (datetime(2026, 11, 14, 12, 30, tzinfo=JST), datetime(2026, 11, 14, 14, 0, tzinfo=JST)),
    ]
    spans = review_day24.resolve_day_sleep_spans(
        win_lo=win_lo,
        win_hi=win_hi,
        now_loc=now_loc,
        tz=JST,
        sleep_hours=7.0,
        sleep_notes=[],
        active_spans=active,
    )
    assert len(spans) == 1
    assert spans[0]["start_time"] == "05:30"
    assert spans[0]["end_time"] == "12:30"

    # 场景 B：无任何真实睡眠记录（sleep_hours=None, sample_segments=[]），即使全天静默或低心率，也绝不编造睡眠段
    no_record_spans = review_day24.resolve_day_sleep_spans(
        win_lo=win_lo,
        win_hi=win_hi,
        now_loc=now_loc,
        tz=JST,
        sleep_hours=None,
        sleep_notes=[],
        sample_segments=[],
        active_spans=[],
    )
    assert no_record_spans == []


def test_24h_reconstruction_merges_continuous_ledger_and_dual_screen():
    win_lo = datetime(2026, 11, 14, 0, 0, tzinfo=JST)
    win_hi = datetime(2026, 11, 15, 0, 0, tzinfo=JST)
    now_loc = datetime(2026, 11, 14, 20, 0, tzinfo=JST)

    sleep_spans = [
        {
            "start": datetime(2026, 11, 14, 0, 0, tzinfo=JST),
            "end": datetime(2026, 11, 14, 8, 0, tzinfo=JST),
            "start_time": "00:00",
            "end_time": "08:00",
            "minutes": 480,
            "hours": 8.0,
            "full_hours": 9.0,
            "carry_prev": "承接前夜 23:00 · 整觉 9.0h",
            "carry_next": "",
            "source": "health_segments",
            "label": "睡眠记录",
        }
    ]
    mac_min = {i: 0.0 for i in range(24)}
    mac_apps = {i: {} for i in range(24)}
    # 11:00–14:00 (slot 11, 12, 13) 深度编码，且 12:00 (slot 12) 同时刷了 24 分钟手机
    for sl in (11, 12, 13):
        mac_min[sl] = 48.0
        mac_apps[sl] = {"Cursor": 40.0, "Ghostty": 8.0}
    phone_min = {i: 0.0 for i in range(24)}
    phone_min[8] = 28.0   # 08:00 醒来刷手机
    phone_min[12] = 24.0  # 12:00 双屏并行
    phone_app = {8: "X", 12: "YouTube"}

    rec = review_day24.build_day_24h_reconstruction(
        win_lo=win_lo,
        win_hi=win_hi,
        now_loc=now_loc,
        sleep_spans=sleep_spans,
        mac_slot_min=mac_min,
        mac_slot_apps=mac_apps,
        mac_synced=True,
        phone_slot_min=phone_min,
        phone_slot_app=phone_app,
        phone_slot_live={},
        phone_live_spans=[],
        phone_horizon=now_loc,
        places=[{"id": 1, "label": "图书馆研究区", "area": "文京区", "start_time": "15:00", "end_time": "17:30"}],
        footprints=None,
        sessions=[{"id": 77, "title": "进度讨论", "start_time": "15:30", "end_time": "16:10", "duration_minutes": 40, "flagged": True}],
        events=[{"title": "下午组会", "start_time": "15:30", "end_time": "16:30", "all_day": False, "location": "3楼"}],
        deliverables=[{"id": 5, "project": "箱庭", "title": "时间节律合流", "state": "deployed", "updated_time": "13:20"}],
        talk_lines=[{"at": "16:20", "where": "对话", "text": "刚讨论完下周计划。"}],
        tx_items=[],
        resting_hr=56,
    )

    assert len(rec["segments"]) == 96
    # slot 12 (q=48..51) 既有 Mac 深度又有手机占比 >= 18%，供前端画双轨叠放
    seg_noon = rec["segments"][48]
    assert seg_noon["track"] == "mac_deep"
    assert seg_noon["phone_pct"] >= 30

    blocks = rec["day_blocks"]
    assert 4 <= len(blocks) <= 10
    assert blocks[0]["kind"] == "sleep"
    assert blocks[0]["start_time"] == "00:00" and blocks[0]["end_time"] == "08:00"
    assert blocks[0]["carry_prev"] == "承接前夜 23:00 · 整觉 9.0h"
    assert blocks[-1]["end_time"] == "20:00"
    for a, b in zip(blocks, blocks[1:]):
        assert a["end_time"] == b["start_time"], f"时间块出现断裂：{a} -> {b}"

    place_blk = next(b for b in blocks if b["kind"] == "place")
    assert place_blk["title"] == "图书馆研究区"
    comp_kinds = {c["kind"] for c in place_blk["companions"]}
    assert {"session", "event", "talk"} <= comp_kinds


def test_cross_midnight_sleep_and_work_carry_annotations():
    # 跨午夜同一场睡眠（11-18 19:48 -> 11-19 04:56，中间 23:33–23:45 短醒 12 分钟，真实有效整觉 8.9h）
    segs = [
        (datetime(2026, 11, 18, 19, 48, tzinfo=JST), datetime(2026, 11, 18, 23, 33, tzinfo=JST), "睡眠"),
        (datetime(2026, 11, 18, 23, 45, tzinfo=JST), datetime(2026, 11, 19, 4, 56, tzinfo=JST), "睡眠"),
    ]
    now_loc = datetime(2026, 11, 19, 9, 0, tzinfo=JST)

    sp_18 = review_day24.resolve_day_sleep_spans(
        win_lo=datetime(2026, 11, 18, 0, 0, tzinfo=JST),
        win_hi=datetime(2026, 11, 19, 0, 0, tzinfo=JST),
        now_loc=now_loc,
        tz=JST,
        sleep_hours=3.9,
        sleep_notes=[],
        sample_segments=segs,
    )
    assert len(sp_18) == 1
    assert sp_18[0]["start_time"] == "19:48" and sp_18[0]["end_time"] == "24:00"
    assert "延至次日 04:56" in sp_18[0]["carry_next"] and "8.9h" in sp_18[0]["carry_next"]
    sum_18 = review_day24.summarize_day_sleep(sp_18, date(2026, 11, 18))
    assert sum_18["extends_only"] is True and sum_18["eval_hours"] is None and sum_18["primary_full_hours"] == 8.9

    sp_19 = review_day24.resolve_day_sleep_spans(
        win_lo=datetime(2026, 11, 19, 0, 0, tzinfo=JST),
        win_hi=datetime(2026, 11, 20, 0, 0, tzinfo=JST),
        now_loc=now_loc,
        tz=JST,
        sleep_hours=5.3,
        sleep_notes=[],
        sample_segments=segs,
    )
    assert len(sp_19) == 1
    assert sp_19[0]["start_time"] == "00:00" and sp_19[0]["end_time"] == "04:56"
    assert "承接前夜 19:48" in sp_19[0]["carry_prev"] and "8.9h" in sp_19[0]["carry_prev"]
    sum_19 = review_day24.summarize_day_sleep(sp_19, date(2026, 11, 19))
    assert sum_19["extends_only"] is False and sum_19["eval_hours"] == 8.9

    # 跨午夜整觉绝不触发任何一天的「睡眠不足 / 偏少」误报
    from hakoniwa import domains, review_hub
    eps = domains.merge_sleep_episodes(segs, JST)
    assert len(eps) == 1 and eps[0]["wake_date"] == date(2026, 11, 19) and abs(eps[0]["asleep_hours"] - 8.93) < 0.05
    by_day, cov = domains.daily_sleep_from_episodes(eps)
    assert date(2026, 11, 19) in by_day and date(2026, 11, 18) not in by_day and cov == {date(2026, 11, 18), date(2026, 11, 19)}

    m_18 = review_hub._build_deterministic_mentor_critique(
        on_d=date(2026, 11, 18), is_today=False, events=[], carryovers=[],
        mac_synced=True, mac_total_min=300, mac_deep_min=150, phone_synced=False, phone_min=0,
        sleep_hours=sum_18["eval_hours"], sleep_note=sum_18["mentor_note"],
        sessions=[], unapplied_promise_count=0, expense_jpy=0,
    )
    m_19 = review_hub._build_deterministic_mentor_critique(
        on_d=date(2026, 11, 19), is_today=True, events=[], carryovers=[],
        mac_synced=True, mac_total_min=300, mac_deep_min=150, phone_synced=False, phone_min=0,
        sleep_hours=sum_19["eval_hours"], sleep_note=sum_19["mentor_note"],
        sessions=[], unapplied_promise_count=0, expense_jpy=0,
    )
    for m in (m_18, m_19):
        txt = f"{m['headline']} {m['body']} {m['calibration']}"
        assert "偏少" not in txt and "警戒线" not in txt and "补觉" not in txt

    # 跨午夜连续桌面创作（通宵未睡）的首尾连贯标注
    rec_allnight = review_day24.build_day_24h_reconstruction(
        win_lo=datetime(2026, 11, 18, 0, 0, tzinfo=JST),
        win_hi=datetime(2026, 11, 19, 0, 0, tzinfo=JST),
        now_loc=now_loc,
        sleep_spans=[],
        mac_slot_min={h: 50.0 for h in range(24)},
        mac_slot_apps={h: {"Cursor": 50.0} for h in range(24)},
        mac_synced=True,
        phone_slot_min={}, phone_slot_app={}, phone_slot_live={}, phone_live_spans=[], phone_horizon=now_loc,
        places=[], footprints=None, sessions=[], events=[], deliverables=[], talk_lines=[], tx_items=[],
        prev_active_since="21:00",
        next_active_until="03:00",
    )
    assert rec_allnight["day_blocks"][0]["carry_prev"] == "承接前夜 21:00 连续活跃"
    assert rec_allnight["day_blocks"][-1]["carry_next"] == "跨午夜延续至次日 03:00"


def test_home_badge_allnighter_no_morning_buffer_and_deliverable_noise_filtered():
    win_lo = datetime(2026, 11, 18, 0, 0, tzinfo=JST)
    win_hi = datetime(2026, 11, 19, 0, 0, tzinfo=JST)
    now_loc = datetime(2026, 11, 19, 10, 0, tzinfo=JST)
    rec = review_day24.build_day_24h_reconstruction(
        win_lo=win_lo,
        win_hi=win_hi,
        now_loc=now_loc,
        sleep_spans=[],
        mac_slot_min={0: 55.0, 1: 55.0, 2: 50.0, 4: 45.0, 5: 45.0},
        mac_slot_apps={h: {"Cursor": 50.0} for h in (0, 1, 2, 4, 5)},
        mac_synced=True,
        phone_slot_min={8: 55.0},
        phone_slot_app={8: "Bilibili"},
        phone_slot_live={8: False},
        phone_live_spans=[],
        phone_horizon=now_loc,
        places=[
            {"label": "家", "start_time": "03:00", "end_time": "04:00"},
            {"label": "停留点 2", "start_time": "10:00", "end_time": "11:00"},
        ],
        footprints=None,
        sessions=[],
        events=[],
        deliverables=[
            {"id": 1, "project": "箱庭", "title": "复查超时，稍后自动再试", "state": "deployed", "updated_time": "05:10"},
            {"id": 2, "project": "箱庭", "title": "修复跨夜睡眠归属", "state": "deployed", "updated_time": "05:20"},
        ],
        talk_lines=[],
        tx_items=[],
    )
    blocks = rec["day_blocks"]
    home_blk = next(b for b in blocks if b["start_time"] == "03:00")
    assert home_blk["badge"] == "在家"
    anon_blk = next(b for b in blocks if b["start_time"] == "10:00")
    assert "停留点 2" not in anon_blk["title"] and anon_blk["title"] == "外出停留"
    ph_blk = next(b for b in blocks if b["kind"] == "phone")
    assert ph_blk["badge"] == "手机屏幕" and "醒来缓冲" not in ph_blk["title"]
    deliv_titles = [c["title"] for b in blocks for c in (b.get("companions") or []) if c["kind"] == "deliverable"]
    assert deliv_titles == ["修复跨夜睡眠归属"]


