"""Overland 连续定位、Apple Pay 交易接入与东京铁道折线插值测试。"""

from __future__ import annotations

import base64
from datetime import datetime, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from hakoniwa import connectors, map_match, tokyo_rail
from hakoniwa.seal import Sealer


class _FakeConn:
    """最小化 asyncpg 连接桩，模拟单事务内 SQL 执行与冲突去重。"""

    def __init__(self) -> None:
        self.gps_seen: set[tuple[str, str, datetime]] = set()
        self.tx_seen: set[tuple[str, str]] = set()
        self.tap_seen: set[str] = set()
        self.tx_rows: list[tuple] = []
        self.tap_rows: list[tuple] = []
        self.gps_rows: list[tuple[datetime, str]] = []

    class _Tx:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

    def transaction(self):
        return self._Tx()

    async def fetchrow(self, sql: str, *args):
        if "FROM gps_points" in sql and self.gps_rows:
            lo, hi, target = args[0], args[1], args[2]
            cands = [(abs((ts - target).total_seconds()), sealed) for ts, sealed in self.gps_rows if lo <= ts <= hi]
            if cands:
                cands.sort(key=lambda x: x[0])
                return {"payload_sealed": cands[0][1]}
        return None

    async def fetch(self, sql: str, *args):
        if "FROM transit_taps" in sql:
            lo, hi, excl_ext = args[0], args[1], args[2]
            hits = []
            for idx, r in enumerate(self.tap_rows, start=1):
                # r = (dt, card, display_merchant, amt, st_name, tap_sealed, ext_id)
                if lo <= r[0] <= hi and r[6] != excl_ext:
                    hits.append({
                        "id": idx,
                        "tapped_at": r[0],
                        "card": r[1],
                        "amount": r[3],
                        "station_name": r[4],
                        "payload_sealed": r[5],
                        "ext_id": r[6],
                    })
            hits.sort(key=lambda x: x["tapped_at"], reverse=True)
            return hits[:6]
        return []

    async def execute(self, sql: str, *args):
        if "UPDATE transit_taps SET payload_sealed" in sql:
            tid = args[1] - 1
            if 0 <= tid < len(self.tap_rows):
                row = list(self.tap_rows[tid])
                row[5] = args[0]
                self.tap_rows[tid] = tuple(row)
            return "UPDATE 1"
        if "INSERT INTO gps_points" in sql:
            key = ("overland", args[1], args[0])
            if key in self.gps_seen:
                return "INSERT 0 0"
            self.gps_seen.add(key)
            self.gps_rows.append((args[0], args[2]))
            return "INSERT 0 1"
        if "INSERT INTO transactions" in sql:
            key = ("connector:apple-pay", args[5])
            if key in self.tx_seen:
                return "INSERT 0 0"
            self.tx_seen.add(key)
            self.tx_rows.append(args)
            return "INSERT 0 1"
        if "INSERT INTO transit_taps" in sql:
            if args[6] in self.tap_seen:
                return "INSERT 0 0"
            self.tap_seen.add(args[6])
            self.tap_rows.append(args)
            return "INSERT 0 1"
        return "OK"


def test_tokyo_rail_find_path_between_shinjuku_and_daimon():
    path = tokyo_rail.find_rail_path(35.6973, 139.683, 35.6569, 139.754)
    assert path is not None
    names = [p["name"] for p in path["points"]]
    assert len(names) >= 5
    assert "大門" in names


@pytest.mark.asyncio
async def test_ingest_overland_dedup_and_response():
    conn = _FakeConn()
    sealer = Sealer(base64.b64encode(b"0" * 32).decode())
    payload = {
        "locations": [
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [139.7016, 35.6581]},
                "properties": {
                    "timestamp": "2026-11-18T10:00:00+09:00",
                    "speed": 1.4,
                    "horizontal_accuracy": 8.0,
                    "motion": ["walking"],
                    "device_id": "iphone-1",
                },
            },
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [0, 0]},
                "properties": {"timestamp": "2026-11-18T10:01:00+09:00"},
            },
        ]
    }
    res1 = await connectors.ingest_overland(conn, sealer, payload)
    assert res1 == {"result": "ok", "imported": 1, "skipped": 1}
    res2 = await connectors.ingest_overland(conn, sealer, payload)
    assert res2 == {"result": "ok", "imported": 0, "skipped": 2}


@pytest.mark.asyncio
async def test_ingest_apple_pay_records_all_transactions_and_transit_taps():
    conn = _FakeConn()
    sealer = Sealer(base64.b64encode(b"0" * 32).decode())
    now_local = datetime(2026, 11, 18, 12, 0, tzinfo=ZoneInfo("Asia/Tokyo"))
    payload = {
        "events": [
            {
                "occurred_at": "2026-11-18T10:05:00+09:00",
                "card": "Suica",
                "merchant": "都営地下鉄",
                "amount": "¥220",
                "lat": 35.6569,
                "lon": 139.754,
                "location_name": "芝公園",
            },
            {
                "occurred_at": "2026-11-18T12:30:00+09:00",
                "card": "Visa",
                "merchant": "セブン-イレブン",
                "amount": 580,
                "lat": 35.731,
                "lon": 139.709,
            },
        ]
    }
    res = await connectors.ingest_apple_pay(conn, sealer, payload, "owner", now_local)
    assert res == {"imported": 2, "skipped": 0, "taps": 1}
    assert conn.tx_rows[0][3] == "交通"
    assert conn.tx_rows[0][1] == Decimal("220")
    assert conn.tx_rows[1][3] == "餐饮"
    assert conn.tx_rows[1][1] == Decimal("580")
    assert len(conn.tap_rows) == 1


@pytest.mark.asyncio
async def test_ingest_apple_pay_commuter_pass_zero_amount_and_gps_fallback():
    import json

    conn = _FakeConn()
    sealer = Sealer(base64.b64encode(b"0" * 32).decode())
    now_local = datetime(2026, 11, 19, 18, 5, tzinfo=ZoneInfo("Asia/Tokyo"))

    # 先写一条同秒 GPS 点（距新宿站约 50m），再模拟后台 AppIntent 拿不到坐标且 PASMO 定期券金额为空
    await connectors.ingest_overland(
        conn,
        sealer,
        {
            "locations": [
                {
                    "type": "Feature",
                    "geometry": {"type": "Point", "coordinates": [139.7005, 35.6895]},
                    "properties": {"timestamp": "2026-11-19T18:03:02+09:00", "horizontal_accuracy": 18.0},
                }
            ]
        },
    )
    res = await connectors.ingest_apple_pay(
        conn,
        sealer,
        {
            "events": [
                {
                    "ext_id": "ap:pass-1",
                    "occurred_at": "2026-11-19T18:03:03+09:00",
                    "card": "PASMO定期券",
                    "merchant": "",
                    "amount": "",
                    "currency": "JPY",
                },
                {
                    "ext_id": "ap:suica-deep-subway",
                    "occurred_at": "2026-11-19T12:00:00+09:00",
                    "card": "My Suica",
                    "merchant": "My Suica",
                    "amount": "0",
                    "currency": "JPY",
                },
                {
                    "ext_id": "ap:empty-near-station",
                    "occurred_at": "2026-11-19T18:03:05+09:00",
                    "card": "",
                    "merchant": "",
                    "amount": "",
                    "currency": "JPY",
                },
                {
                    "ext_id": "ap:empty-far",
                    "occurred_at": "2026-11-19T10:00:00+09:00",
                    "card": "",
                    "merchant": "",
                    "amount": "",
                    "currency": "JPY",
                },
            ]
        },
        "key:hibi",
        now_local,
    )
    assert res == {"imported": 0, "skipped": 1, "taps": 3}
    assert len(conn.tx_rows) == 0
    assert len(conn.tap_rows) == 3
    # 第 1 条：PASMO定期券由同秒 gps_points 自动补齐坐标和站名
    assert conn.tap_rows[0][1] == "PASMO定期券"
    assert conn.tap_rows[0][4] != ""
    p0 = json.loads(sealer.open(conn.tap_rows[0][5]))
    assert p0["gps_fallback"] is True and p0["lat"] is not None
    # 第 2 条：无 GPS 兜底的地下闸机刷卡也留痕，不静默丢弃
    assert conn.tap_rows[1][1] == "My Suica"
    assert conn.tap_rows[1][4] == ""
    p1 = json.loads(sealer.open(conn.tap_rows[1][5]))
    assert p1["lat"] is None
    # 诊断摘要只记计数，不泄露卡名与商户原文
    meta = connectors.apple_pay_audit_meta({"events": [{"card": "PASMO定期券", "merchant": "秘", "amount": ""}]})
    assert meta == {
        "count": 1,
        "has_card": 1,
        "has_merchant": 1,
        "amt_raw_nonempty": 0,
        "amt_gt_0": 0,
        "has_coord": 0,
        "has_loc": 0,
        "transit_hint": 0,
    }


def test_tokyo_rail_estimate_fare_2026_ic_tariffs():
    # 单社东京メトロ长区间与中区间
    f1 = tokyo_rail.estimate_fare("中野新橋", "小竹向原")
    assert f1 is not None and f1["fare_yen"] == 252 and f1["operators"] == ["東京メトロ"]
    f2 = tokyo_rail.estimate_fare("池袋", "中野新橋")
    assert f2 is not None and f2["fare_yen"] == 209 and f2["operators"] == ["東京メトロ"]
    # JR 东日本 2026-03 改定后干线 IC 运价
    f3 = tokyo_rail.estimate_fare("新宿", "渋谷")
    assert f3 is not None and f3["fare_yen"] == 199 and f3["operators"] == ["JR東日本"]
    # 東京メトロ ↔ 都営地下鉄 乗継割引 -70 円
    f4 = tokyo_rail.estimate_fare("中野新橋", "大門")
    assert f4 is not None and f4["fare_yen"] == 380 and f4["transfer_discount"] == 70
    # 同站不估价
    assert tokyo_rail.estimate_fare("新宿", "新宿") is None


@pytest.mark.asyncio
async def test_ingest_apple_pay_pairs_entry_exit_and_writes_estimated_fare_transaction():
    import json

    conn = _FakeConn()
    sealer = Sealer(base64.b64encode(b"0" * 32).decode())
    now_local = datetime(2026, 11, 19, 18, 10, tzinfo=ZoneInfo("Asia/Tokyo"))

    # 模拟一天两趟完整往返（4 次零金额刷卡 + 对应同秒 GPS）：
    # 第 1 趟：15:15 中野新橋进 -> 15:50 小竹向原出（¥252）
    # 第 2 趟：17:12 池袋进 -> 18:03 中野新橋出（¥209）
    await connectors.ingest_overland(
        conn,
        sealer,
        {
            "locations": [
                {"type": "Feature", "geometry": {"type": "Point", "coordinates": [139.673997, 35.692123]}, "properties": {"timestamp": "2026-11-19T15:15:03+09:00", "horizontal_accuracy": 14.0}},
                {"type": "Feature", "geometry": {"type": "Point", "coordinates": [139.678572, 35.743803]}, "properties": {"timestamp": "2026-11-19T15:50:20+09:00", "horizontal_accuracy": 20.0}},
                {"type": "Feature", "geometry": {"type": "Point", "coordinates": [139.711085, 35.730256]}, "properties": {"timestamp": "2026-11-19T17:12:23+09:00", "horizontal_accuracy": 13.0}},
                {"type": "Feature", "geometry": {"type": "Point", "coordinates": [139.673997, 35.692123]}, "properties": {"timestamp": "2026-11-19T18:03:02+09:00", "horizontal_accuracy": 21.0}},
            ]
        },
    )

    taps_seq = [
        {"ext_id": "ap:ride1-in", "occurred_at": "2026-11-19T15:15:04+09:00", "card": "My Suica", "merchant": "", "amount": ""},
        {"ext_id": "ap:ride1-out", "occurred_at": "2026-11-19T15:50:27+09:00", "card": "My Suica", "merchant": "", "amount": ""},
        {"ext_id": "ap:ride2-in", "occurred_at": "2026-11-19T17:12:24+09:00", "card": "My Suica", "merchant": "", "amount": ""},
        {"ext_id": "ap:ride2-out", "occurred_at": "2026-11-19T18:03:03+09:00", "card": "My Suica", "merchant": "", "amount": ""},
    ]
    r1 = await connectors.ingest_apple_pay(conn, sealer, {"events": [taps_seq[0]]}, "key:hibi", now_local)
    assert r1 == {"imported": 0, "skipped": 0, "taps": 1}
    r2 = await connectors.ingest_apple_pay(conn, sealer, {"events": [taps_seq[1]]}, "key:hibi", now_local)
    assert r2 == {"imported": 1, "skipped": 0, "taps": 1}
    # 第 2 趟进站不应误配第 1 趟已关闭的出站
    r3 = await connectors.ingest_apple_pay(conn, sealer, {"events": [taps_seq[2]]}, "key:hibi", now_local)
    assert r3 == {"imported": 0, "skipped": 0, "taps": 1}
    r4 = await connectors.ingest_apple_pay(conn, sealer, {"events": [taps_seq[3]]}, "key:hibi", now_local)
    assert r4 == {"imported": 1, "skipped": 0, "taps": 1}

    # 重放第 2 趟出站必须严格幂等，不重复入账
    r4_dup = await connectors.ingest_apple_pay(conn, sealer, {"events": [taps_seq[3]]}, "key:hibi", now_local)
    assert r4_dup == {"imported": 0, "skipped": 1, "taps": 0}

    assert len(conn.tap_rows) == 4
    assert len(conn.tx_rows) == 2
    assert conn.tx_rows[0][1] == Decimal("252")
    assert conn.tx_rows[0][3] == "交通"
    assert conn.tx_rows[0][4] == "中野新橋 → 小竹向原（估算）"
    assert "估算IC票价" in sealer.open(conn.tx_rows[0][6])
    assert conn.tx_rows[1][1] == Decimal("209")
    assert conn.tx_rows[1][4] == "池袋 → 中野新橋（估算）"
    exit1_meta = json.loads(sealer.open(conn.tap_rows[1][5]))
    assert exit1_meta["tap_role"] == "exit" and exit1_meta["from_station"] == "中野新橋" and exit1_meta["fare_yen"] == 252


@pytest.mark.asyncio
async def test_map_match_uses_cache_and_skips_rail_or_gap():
    class _CacheConn:
        def __init__(self):
            self.cache = {}

        async def fetchval(self, sql, *args):
            return self.cache.get(args[0])

        async def execute(self, sql, *args):
            self.cache[args[0]] = args[2]
            return "INSERT 0 1"

    conn = _CacheConn()
    pts = [
        [35.691, 139.674, 1000, 4.0],
        [35.692, 139.675, 1060, 4.2],
        [35.693, 139.676, 1120, 4.5],
        [35.694, 139.677, 1180, 4.1],
    ]
    h = map_match._seg_hash("foot", pts)
    conn.cache[h] = '[[35.6911,139.6741,1000,4.2],[35.6941,139.6771,1180,4.2]]'

    segs = [
        {"mode": "walking", "is_gap": False, "distance_m": 420.0, "points": list(pts)},
        {"mode": "transit", "is_gap": False, "rail_label": "A→B", "distance_m": 3000.0, "points": list(pts)},
    ]
    await map_match.match_segments(conn, segs, base_url="http://127.0.0.1:9999")
    assert segs[0].get("map_matched") is True
    assert segs[0]["points"][0][0] == 35.6911
    assert segs[1].get("map_matched") is None
