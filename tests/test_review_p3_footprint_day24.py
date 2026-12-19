"""阶段 3 足迹纠偏/主源融合/OSRM 速度渐变保留/铁道换乘与诚实时间块回归测试。"""

from __future__ import annotations

import base64
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from hakoniwa import footprint, map_match, review_day24, review_footprints, review_hub, screen_time, tokyo_rail
from hakoniwa.seal import Sealer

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


def test_clean_gps_drops_indoor_multipath_spike_and_keeps_transit_tap():
    t0 = datetime(2026, 11, 20, 21, 27, 0, tzinfo=JST)
    pts = [
        {"lat": 35.69000, "lon": 139.67000, "dt": t0, "speed": 0.0, "acc": 12.0, "src": "overland"},
        # 2 秒瞬跳 ~28m 后立刻弹回原位（典型室内多径漂移毛刺）
        {"lat": 35.69025, "lon": 139.67000, "dt": t0 + timedelta(seconds=2), "speed": 13.8, "acc": 25.0, "src": "overland"},
        {"lat": 35.69001, "lon": 139.67001, "dt": t0 + timedelta(seconds=4), "speed": 0.0, "acc": 10.0, "src": "overland"},
        # 刷卡锚点必须保留，不得被当飞点剔除
        {"lat": 35.69250, "lon": 139.67100, "dt": t0 + timedelta(seconds=6), "speed": None, "acc": 30.0, "src": "overland", "transit_tap": True},
        {"lat": 35.69002, "lon": 139.67000, "dt": t0 + timedelta(seconds=9), "speed": 0.0, "acc": 10.0, "src": "overland"},
    ]
    cleaned = review_footprints._clean_gps_route_points(pts)
    assert len(cleaned) == 4
    assert all(abs(p["lat"] - 35.69025) > 1e-6 for p in cleaned)
    assert any(p.get("transit_tap") for p in cleaned)


def test_auto_detect_stops_survives_brief_drift_and_uses_median_center():
    t0 = datetime(2026, 11, 25, 2, 0, tzinfo=JST)
    pts = [
        {"lat": 35.69000, "lon": 139.67000, "dt": t0 + timedelta(minutes=i * 10), "speed": 0.0, "acc": 10.0}
        for i in range(6)
    ]
    # 中间插入 1 个 80m 瞬时漂移点，60 秒后立刻回弹
    pts.append({"lat": 35.69072, "lon": 139.67000, "dt": t0 + timedelta(minutes=61), "speed": 0.0, "acc": 45.0})
    pts.extend(
        {"lat": 35.69001, "lon": 139.67001, "dt": t0 + timedelta(minutes=62 + i * 10), "speed": 0.0, "acc": 10.0}
        for i in range(4)
    )
    stops = review_footprints._auto_detect_stops_from_route(pts)
    assert len(stops) == 1
    assert stops[0]["arr_dt"] == t0
    assert stops[0]["dep_dt"] == t0 + timedelta(minutes=92)
    # 中位数坐标稳定在真实中心附近（不被 80m 离群点拉偏）
    assert review_footprints._haversine_m(35.69000, 139.67000, stops[0]["lat"], stops[0]["lon"]) < 5.0


@pytest.mark.asyncio
async def test_place_anchors_stabilize_home_drift_and_keep_outside_stops():
    class _FakeFootprintConn:
        def __init__(self) -> None:
            self.settings: dict[str, str] = {}

        async def fetchval(self, sql: str, *args):
            if "FROM settings" in sql:
                return self.settings.get(args[0])
            return None

        async def execute(self, sql: str, *args):
            if "INSERT INTO settings" in sql:
                self.settings[args[0]] = args[1]
            return "OK"

        async def fetch(self, sql: str, *args):
            return []

    conn = _FakeFootprintConn()
    sealer = Sealer(base64.b64encode(b"1" * 32).decode())
    home_lat, home_lon = 35.690000, 139.670000

    saved, all_anchors = await review_footprints.save_place_anchor(
        conn,
        sealer,
        {
            "name": "家",
            "lat": home_lat,
            "lon": home_lon,
            "radius_m": 65,
            "is_home": True,
            "address": "示例町2-16-7",
            "aliases": ["示例町2丁目16-7"],
        },
        actor="owner",
    )
    assert saved["id"] == "home" and len(all_anchors) == 1
    # 加密存储，settings 表中不得泄露明文地名或地址
    raw_stored = conn.settings[review_footprints.PLACE_ANCHORS_KEY]
    assert "示例町" not in raw_stored
    reloaded = await review_footprints.load_place_anchors(conn, sealer)
    assert len(reloaded) == 1 and reloaded[0]["radius_m"] == 65
    assert review_footprints.match_anchor_by_name("示例町2丁目16-7", reloaded)["id"] == "home"

    # 场景 A：整天在家 + 室内 15~35m 漂移 + 00:00 无结束时间 110m 幽灵偏点 + 设备误报 320m 里程
    day_home = date(2026, 11, 24)
    t_base = datetime(2026, 11, 24, 3, 0, tzinfo=JST)
    home_bundle = {
        "route": [
            {"lat": home_lat + (0.00012 if i % 2 else -0.00008), "lon": home_lon + (0.00010 if i % 3 else 0.0),
             "dt": t_base + timedelta(minutes=i * 20), "speed": 0.4, "acc": 18.0, "src": "overland"}
            for i in range(12)
        ],
        "stops": [
            # 00:00 无结束时间的跨日偏点（约 110m 外，周边无真实轨迹）
            {"lat": home_lat + 0.0010, "lon": home_lon, "arr_dt": datetime(2026, 11, 24, 0, 0, tzinfo=JST), "dep_dt": None, "name": "示例町2丁目"},
            # 瞬时离开事件（0 分钟）必须被忽略
            {"lat": home_lat + 0.0015, "lon": home_lon, "arr_dt": t_base + timedelta(hours=2), "dep_dt": t_base + timedelta(hours=2), "name": "离开 家"},
        ],
        "motions": [],
        "reported_distance_m": 320.0,
        "reported_moving_s": 240,
    }
    res_home = await review_footprints._build_day_footprint_summary(
        conn, sealer, on_d=day_home, tz=JST, active_sessions=[], raw_day_bundle=home_bundle, compact=False
    )
    assert res_home["stop_count"] == 1
    assert res_home["stops"][0]["name"] == "家"
    assert res_home["stops"][0]["lat"] == home_lat and res_home["stops"][0]["lon"] == home_lon
    assert res_home["stops"][0]["anchor_id"] == "home"
    assert res_home["segments"] == []
    assert res_home["distance_m"] == 0 and res_home["moving_minutes"] == 0

    # 场景 B：有外出日——家附近 18m 漂移门牌归一为「家」，115m 外路过点绝不误吸为家
    day_out = date(2026, 11, 25)
    t1 = datetime(2026, 11, 25, 8, 0, tzinfo=JST)
    out_bundle = {
        "route": [
            {"lat": home_lat + 0.00010, "lon": home_lon, "dt": t1, "speed": 0.1, "acc": 12.0, "src": "overland"},
            {"lat": home_lat - 0.00009, "lon": home_lon + 0.00008, "dt": t1 + timedelta(minutes=15), "speed": 0.1, "acc": 12.0, "src": "overland"},
            {"lat": home_lat + 0.00105, "lon": home_lon, "dt": t1 + timedelta(minutes=25), "speed": 1.3, "acc": 10.0, "src": "overland"},
            {"lat": home_lat + 0.00105, "lon": home_lon + 0.00005, "dt": t1 + timedelta(minutes=40), "speed": 0.0, "acc": 10.0, "src": "overland"},
            {"lat": home_lat + 0.00014, "lon": home_lon - 0.00006, "dt": t1 + timedelta(minutes=60), "speed": 0.2, "acc": 14.0, "src": "overland"},
        ],
        "stops": [
            {"lat": home_lat + 0.00012, "lon": home_lon, "arr_dt": t1, "dep_dt": t1 + timedelta(minutes=20), "name": "示例町2丁目19-5"},
            {"lat": home_lat + 0.00105, "lon": home_lon, "arr_dt": t1 + timedelta(minutes=25), "dep_dt": t1 + timedelta(minutes=40), "name": "示例町2丁目26-9"},
            {"lat": home_lat + 0.00014, "lon": home_lon - 0.00006, "arr_dt": t1 + timedelta(minutes=55), "dep_dt": t1 + timedelta(hours=3), "name": "示例町2丁目16-8"},
        ],
        "motions": [],
        "reported_distance_m": 0.0,
        "reported_moving_s": 0,
    }
    res_out = await review_footprints._build_day_footprint_summary(
        conn, sealer, on_d=day_out, tz=JST, active_sessions=[], raw_day_bundle=out_bundle, compact=False
    )
    names = [s["name"] for s in res_out["stops"]]
    assert names == ["家", "示例町2丁目", "家"]
    assert res_out["stops"][1]["anchor_id"] == ""

    # 删除锚点后恢复为空
    deleted, after_del = await review_footprints.delete_place_anchor(conn, sealer, "home", actor="owner")
    assert deleted is True and after_del == []


def test_infer_home_anchor_from_bundles_uses_median_and_ignores_outliers():
    bundles = {
        date(2026, 11, 17): {"stops": [{"name": "家", "lat": 35.69001, "lon": 139.67002}]},
        date(2026, 11, 18): {"stops": [{"name": "家", "lat": 35.69003, "lon": 139.67001}]},
        date(2026, 11, 19): {"stops": [{"name": "家", "lat": 35.69002, "lon": 139.67000}]},
        # 混入 1 个明显飞出 500m 的坏点，不能拉偏中位数
        date(2026, 11, 20): {"stops": [{"name": "家", "lat": 35.69500, "lon": 139.67500}]},
    }
    anc = review_footprints._infer_home_anchor_from_bundles(bundles)
    assert anc is not None and anc["is_home"] is True and anc["inferred"] is True
    assert review_footprints._haversine_m(35.69002, 139.67001, anc["lat"], anc["lon"]) < 5.0
