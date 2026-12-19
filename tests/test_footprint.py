"""足迹一个解析器（后端规范 4，2026-11-15 需求：「显示的和实际的不一样」）。

回归：复盘认饭耳的 route / stops / motions、按 coordinateSystem 纠偏、读到 4MB；虹夏的上下文另有一套通用取点，
饭耳的文件只取 route（带地名的 stops 丢了）、不纠偏、1.5MB 以上的文件直接没有。现在两边都用 hakoniwa/footprint.py。
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from hakoniwa import fanear_dav, footprint, life_sense, review_hub
from hakoniwa.seal import Sealer

JST = ZoneInfo("Asia/Tokyo")
DAY = date(2026, 11, 12)
NOW = datetime(2026, 11, 12, 9, 20, tzinfo=UTC)   # 东京 18:20

# 饭耳的足迹文件：在上海，坐标是 GCJ-02；停留点带地名
SHANGHAI = {
    "coordinateSystem": "GCJ-02", "date": "2026-11-12", "distanceMeters": 1200, "movingSeconds": 900,
    "route": [{"latitude": 31.2304, "longitude": 121.4737, "time": "2026-11-12T10:00:00+09:00"},
              {"latitude": 31.2352, "longitude": 121.4810, "time": "2026-11-12T10:15:00+09:00"}],
    "stops": [{"latitude": 31.2352, "longitude": 121.4810, "arrival": "2026-11-12T10:15:00+09:00",
               "departure": "2026-11-12T11:00:00+09:00", "name": "外滩"}],
    "motions": [{"start": "2026-11-12T10:00:00+09:00", "end": "2026-11-12T10:15:00+09:00", "kind": "walking"}],
}


def test_fanear_route_keeps_stops_and_is_corrected_to_wgs84():
    parsed = footprint.parse("足迹/2026/11/12/足迹路线.json", json.dumps(SHANGHAI).encode(), JST)
    want = footprint.to_wgs84(31.2304, 121.4737, "GCJ-02")
    assert want != (31.2304, 121.4737)
    assert (parsed["route"][0]["lat"], parsed["route"][0]["lon"]) == want
    assert [s["name"] for s in parsed["stops"]] == ["外滩"] and parsed["motions"][0]["mode"] == "walking"
    assert parsed["file_date"] == DAY and parsed["distance_m"] == 1200


@pytest.mark.asyncio(loop_scope="session")
async def test_nijika_and_review_read_the_same_footprints(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    # 1.5MB 以上、4MB 以下的饭耳文件：原来虹夏那边直接读不到
    t0 = datetime(2026, 11, 12, 12, 0, tzinfo=JST)
    big = {"coordinateSystem": "WGS-84", "date": "2026-11-12",
           "route": [{"latitude": 35.70 + i * 1e-6, "longitude": 139.70, "accuracyMeters": 5.0, "speed": 1.2,
                      "time": (t0 + timedelta(seconds=i)).isoformat(), "note": "x" * 40} for i in range(14000)],
           "stops": [{"latitude": 35.71, "longitude": 139.70, "arrival": "2026-11-12T15:00:00+09:00", "name": "早稻田大学"}]}
    big_body = json.dumps(big).encode()
    assert life_sense.MAX_FILE_BYTES < len(big_body) < footprint.MAX_FILE_BYTES
    async with pool.acquire() as conn:
        await fanear_dav.put(conn, sealer, "足迹/2026/11/12/足迹路线.json", json.dumps(SHANGHAI).encode())
        await fanear_dav.put(conn, sealer, "足迹/2026/11/12/下午.json", big_body)
        feet = await life_sense.footprints_recent(conn, sealer, DAY, NOW)
        full = await life_sense.day_detail(conn, sealer, DAY, JST)
        bundle = (await review_hub._load_gps_days_bundle(conn, sealer, days=[DAY], tz=JST))[DAY]   # noqa: SLF001

    today = feet["today"]
    names = {p["place_name"] for p in today}
    assert {"外滩", "早稻田大学"} <= names                                          # 停留点的地名在
    assert set(today[0]) <= {"at", "place_name", "source", "on_date", "lat", "lon", "departed_at"}   # 字段名不变
    shanghai = [p for p in today if p["source"].endswith("足迹路线.json") and not p["place_name"]]
    assert (shanghai[0]["lat"], shanghai[0]["lon"]) == footprint.to_wgs84(31.2304, 121.4737, "GCJ-02")   # 纠过偏
    assert any(p["source"].endswith("下午.json") for p in today)                    # 大文件读到了
    assert "外滩" in {e["place_name"] for e in full["timeline"]}

    # 复盘读的是同一份：同样的纠偏坐标、同样的停留点
    assert (bundle["route"][0]["lat"], bundle["route"][0]["lon"]) == (shanghai[0]["lat"], shanghai[0]["lon"])
    assert {s["name"] for s in bundle["stops"]} == {"外滩", "早稻田大学"}
    assert bundle["reported_distance_m"] == 1200 and len(bundle["route"]) == 2 + 14000


@pytest.mark.asyncio(loop_scope="session")
async def test_old_footprint_files_do_not_crowd_out_the_day_asked_for(pool, clean, settings):
    # 回归：原来复盘按更新时间从旧到新取前 120 个文件，路径像足迹的老文件攒多了，问的那天的文件就被挤掉
    sealer = Sealer(settings.seal_key.get_secret_value())
    old = json.dumps({"route": [{"latitude": 35.6, "longitude": 139.6, "time": "2026-06-01T10:00:00+09:00"}]}).encode()
    async with pool.acquire() as conn:
        for i in range(footprint.MAX_FILES + 5):
            await fanear_dav.put(conn, sealer, f"location/old-{i}.json", old)
        await fanear_dav.put(conn, sealer, "足迹/2026/11/12/足迹路线.json", json.dumps(SHANGHAI).encode())
        bundle = (await review_hub._load_gps_days_bundle(conn, sealer, days=[DAY], tz=JST))[DAY]   # noqa: SLF001
        feet = await life_sense.footprints_recent(conn, sealer, DAY, NOW)
    assert [s["name"] for s in bundle["stops"]] == ["外滩"]
    assert "外滩" in {p["place_name"] for p in feet["today"]}
