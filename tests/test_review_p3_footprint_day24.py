"""阶段 3 足迹纠偏/主源融合/OSRM 速度渐变保留/铁道换乘与诚实时间块回归测试。"""

from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from hakoniwa import footprint, map_match, review_day24, review_hub, screen_time, tokyo_rail

JST = ZoneInfo("Asia/Tokyo")


def test_gcj02_does_not_corrupt_west_japan_or_korea_coordinates():
    # 大阪、京都、福冈、冲绳、首尔均在旧 137.83°E 包围盒内，必须原样保留 WGS-84
    for lat, lon in (
        (34.6937, 135.5023),  # Osaka
        (35.0116, 135.7681),  # Kyoto
        (33.5902, 130.4017),  # Fukuoka
        (26.2124, 127.6809),  # Naha
        (37.5665, 126.9780),  # Seoul
        (25.0330, 121.5654),  # Taipei
    ):
        assert footprint.to_wgs84(lat, lon, "GCJ-02") == (round(lat, 6), round(lon, 6))
    # 中国大陆（如上海、北京）声明 GCJ-02 时正常纠偏
    sh_lat, sh_lon = footprint.to_wgs84(31.2304, 121.4737, "GCJ-02")
    assert abs(sh_lat - 31.2304) > 0.0005 or abs(sh_lon - 121.4737) > 0.0005


def test_map_match_arc_interpolation_preserves_speed_gradient():
    src = [
        [35.6900, 139.7000, 1000, 3.0],
        [35.6920, 139.7000, 1060, 12.0],
        [35.6940, 139.7000, 1120, 36.0],
    ]
    coords = [
        [139.7000, 35.6900],
        [139.7000, 35.6910],
        [139.7000, 35.6920],
        [139.7000, 35.6930],
        [139.7000, 35.6940],
    ]
    out = map_match._interpolate_along_arc(coords, src)
    speeds = [p[3] for p in out]
    assert speeds[0] == 3.0
    assert speeds[2] == 12.0
    assert speeds[-1] == 36.0
    assert len(set(speeds)) >= 4  # 绝不是单一常量 avg_spd


def test_prefer_primary_route_source_eliminates_dual_source_zigzag():
    t0 = datetime(2026, 11, 19, 10, 0, tzinfo=JST)
    pts = [
        {"lat": 35.70, "lon": 139.70, "dt": t0, "speed": 1.2, "acc": 10.0, "src": "overland"},
        {"lat": 35.7003, "lon": 139.7003, "dt": t0 + timedelta(seconds=3), "speed": 1.2, "acc": 20.0, "src": "fanear"},
        {"lat": 35.701, "lon": 139.701, "dt": t0 + timedelta(minutes=20), "speed": 1.4, "acc": 15.0, "src": "fanear"},
    ]
    filtered = review_hub._prefer_primary_route_source(pts)
    assert len(filtered) == 2
    assert [p["src"] for p in filtered] == ["overland", "fanear"]


def test_tokyo_rail_alias_transfer_and_no_early_continue():
    # 東京↔大手町 异名换乘可达
    path = tokyo_rail.find_rail_path(35.6812, 139.7671, 35.6938, 139.7034)
    assert path is not None and len(path["points"]) >= 3


def test_screen_time_multi_device_apps_scaled_to_60m_cap():
    t0 = datetime(2026, 11, 19, 14, 0, tzinfo=JST)
    hours = screen_time._by_hour(
        [
            (t0, "dev-a", "mac", 50.0, [("Code", 50.0)]),
            (t0, "dev-b", "mac2", 40.0, [("Browser", 40.0)]),
        ],
        JST,
        "activitywatch",
    )
    h = hours[t0]
    assert h.minutes == 60.0
    assert round(sum(h.apps.values()), 1) <= 60.0


def test_day24_phone_pending_and_git_commits_and_no_deliverable_in_sleep():
    win_lo = datetime(2026, 11, 19, 0, 0, tzinfo=JST)
    win_hi = win_lo + timedelta(days=1)
    now_loc = datetime(2026, 11, 19, 19, 0, tzinfo=JST)
    mac_slot_min = {10: 45.0, 15: 40.0}
    mac_slot_apps = {10: {"Cursor": 45.0}, 15: {"Cursor": 40.0}}
    sleep_spans = [{
        "start": datetime(2026, 11, 19, 1, 0, tzinfo=JST),
        "end": datetime(2026, 11, 19, 7, 30, tzinfo=JST),
        "start_time": "01:00",
        "end_time": "07:30",
        "minutes": 390,
        "hours": 6.5,
        "source": "health_segments",
        "label": "夜间睡眠",
        "carry_prev": "",
        "carry_next": "",
    }]
    pack = review_day24.build_day_24h_reconstruction(
        win_lo=win_lo,
        win_hi=win_hi,
        now_loc=now_loc,
        sleep_spans=sleep_spans,
        mac_slot_min=mac_slot_min,
        mac_slot_apps=mac_slot_apps,
        mac_synced=True,
        phone_slot_min={},
        phone_slot_app={},
        phone_slot_live={},
        phone_live_spans=[],
        phone_horizon=datetime(2026, 11, 19, 12, 0, tzinfo=JST),
        places=[],
        footprints=None,
        sessions=[],
        events=[],
        deliverables=[{"id": 99, "title": "修完复盘模块", "project": "hakoniwa", "state": "deployed", "time": ""}],
        talk_lines=[],
        tx_items=[],
        computer_detail={
            "windows": [],
            "web_domains": [],
            "commits": [{"repo": "hakoniwa", "sha": "abcdef12", "at": "2026-11-19T15:20:00+09:00", "subject": "fix(review): test"}],
        },
    )
    # 15:00 处于 Biome 12:00 之后，phone_pending 必须为 True
    seg_15 = pack["segments"][15 * 4]
    assert seg_15["phone_pending"] is True
    # Git 提交已挂进 15 点左右的工作块
    git_comps = [c for blk in pack["day_blocks"] for c in blk.get("companions") or [] if c.get("kind") == "git"]
    assert len(git_comps) == 1 and "hakoniwa" in git_comps[0]["badge"]
    # 无时间戳交付不能挂进睡眠块
    for blk in pack["day_blocks"]:
        if blk["kind"] == "sleep":
            assert not any(c.get("kind") == "deliverable" for c in blk.get("companions") or [])
