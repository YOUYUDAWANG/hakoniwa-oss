"""阶段 1 复盘数据采集与入口坏账止血回归测试。"""

from __future__ import annotations

import base64
import importlib.util
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from hakoniwa import connectors
from hakoniwa.seal import Sealer

JST = ZoneInfo("Asia/Tokyo")
SEALER = Sealer(base64.b64encode(b"1" * 32).decode())


def _load_collector():
    p = Path(__file__).resolve().parent.parent / "deploy" / "mac" / "alife-collector.py"
    spec = importlib.util.spec_from_file_location("alife_collector_p1", p)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _FakeConn:
    def __init__(self) -> None:
        self.gps_seen: set[tuple[str, str, datetime]] = set()
        self.tx_seen: set[tuple[str, str]] = set()
        self.tap_seen: set[str] = set()
        self.tx_rows: list[tuple] = []
        self.tap_rows: list[tuple] = []

    class _Tx:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

    def transaction(self):
        return self._Tx()

    async def execute(self, sql: str, *args):
        if "INSERT INTO gps_points" in sql:
            key = ("overland", args[1], args[0])
            if key in self.gps_seen:
                return "INSERT 0 0"
            self.gps_seen.add(key)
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


@pytest.mark.asyncio
async def test_suica_at_convenience_store_is_not_transit_tap():
    conn = _FakeConn()
    now_local = datetime(2026, 11, 19, 8, 30, 15, tzinfo=JST)
    payload = {
        "events": [
            {
                "occurred_at": "2026-11-19T08:10:00+09:00",
                "card": "Suica",
                "merchant": "セブン-イレブン 新宿店",
                "amount": "JP¥320",
                "lat": 35.706,
                "lon": 139.719,
            },
            {
                "occurred_at": "2026-11-19T08:15:00+09:00",
                "card": "Suica",
                "merchant": "東京メトロ",
                "amount": "JP¥180",
                "lat": 35.706,
                "lon": 139.719,
            },
            {
                "occurred_at": "2026-11-19T08:20:00+09:00",
                "card": "Visa",
                "merchant": "Refund Shop",
                "amount": "-CN¥88.50",
                "owner": "公司",
            },
        ]
    }
    res = await connectors.ingest_apple_pay(conn, SEALER, payload, "owner", now_local)
    assert res == {"imported": 3, "skipped": 0, "taps": 1}
    assert conn.tx_rows[0][3] == "餐饮"
    assert conn.tx_rows[1][3] == "交通"
    assert conn.tx_rows[2][2] == "CNY"
    assert conn.tx_rows[2][1] == Decimal("88.50")
    assert conn.tx_rows[2][8] == "收入"
    assert conn.tx_rows[2][9] == "公司"
    assert len(conn.tap_rows) == 1


@pytest.mark.asyncio
async def test_apple_pay_missing_timestamp_dedups_within_same_minute():
    conn = _FakeConn()
    t1 = datetime(2026, 11, 19, 9, 12, 3, 100000, tzinfo=JST)
    t2 = datetime(2026, 11, 19, 9, 12, 48, 900000, tzinfo=JST)
    ev = {"card": "Visa", "merchant": "Starbucks", "amount": "550"}
    r1 = await connectors.ingest_apple_pay(conn, SEALER, ev, "owner", t1)
    r2 = await connectors.ingest_apple_pay(conn, SEALER, ev, "owner", t2)
    assert r1["imported"] == 1 and r2["imported"] == 0 and r2["skipped"] == 1


@pytest.mark.asyncio
async def test_overland_rejects_bad_timestamp_and_low_accuracy():
    conn = _FakeConn()
    payload = {
        "locations": [
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [139.70, 35.69]},
                "properties": {"timestamp": "not-a-timestamp", "horizontal_accuracy": 10},
            },
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [139.70, 35.69]},
                "properties": {"timestamp": "2026-11-19T08:00:00+09:00", "horizontal_accuracy": 850},
            },
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [139.70, 35.69]},
                "properties": {"timestamp": "2026-11-19T08:01:00+09:00", "horizontal_accuracy": 18},
            },
        ]
    }
    res = await connectors.ingest_overland(conn, SEALER, payload)
    assert res == {"result": "ok", "imported": 1, "skipped": 2}


def test_apple_health_utc_day_conversion_unit_norm_and_utc_fingerprint():
    today_ = date(2026, 11, 19)
    s_jst = connectors.parse_apple_health(
        {"metrics": [{"kind": "walking_running_distance", "value": 1500, "unit": "m", "measured_at": "2026-11-19T01:30:00+09:00"}]},
        today_,
    )[0]
    s_utc = connectors.parse_apple_health(
        {"metrics": [{"kind": "walking_running_distance", "value": 1.5, "unit": "km", "measured_at": "2026-11-18T16:30:00Z"}]},
        today_,
    )[0]
    assert s_jst["on_date"] == date(2026, 11, 19)
    assert s_utc["on_date"] == date(2026, 11, 19)
    assert s_jst["unit"] == "km" and s_jst["value"] == Decimal("1.5")
    assert s_jst["sample_id"] == s_utc["sample_id"]


def test_collector_photo_events_fingerprint_and_incognito_filter():
    col = _load_collector()
    base = [{"uuid": "U-1", "modified_at": "2026-11-19T01:00:00Z", "favorite": False, "trashed": False, "place": ""}]
    updated = [{"uuid": "U-1", "modified_at": "2026-11-19T02:00:00Z", "favorite": True, "trashed": False, "place": "Shinjuku"}]
    e1 = col.photo_events("macbook", base, "20411")[0]
    e2 = col.photo_events("macbook", updated, "20411")[0]
    assert e1["external_id"] != e2["external_id"]

    ws = datetime(2026, 11, 19, 0, 0, tzinfo=timezone.utc)
    we = datetime(2026, 11, 19, 1, 0, tzinfo=timezone.utc)
    detail = col.aggregate_aw_detail(
        [],
        [],
        [
            {"timestamp": "2026-11-19T00:05:00Z", "duration": 60, "data": {"url": "https://secret.example/x", "title": "Normal", "incognito": True}},
            {"timestamp": "2026-11-19T00:10:00Z", "duration": 60, "data": {"url": "https://bank.example/a", "title": "登录密码"}},
            {"timestamp": "2026-11-19T00:15:00Z", "duration": 60, "data": {"url": "https://github.com/org/repo", "title": "PR #1"}},
        ],
        ws,
        we,
        "macbook",
    )
    assert detail is not None
    domains_got = [d["domain"] for d in detail["payload"]["web_domains"]]
    assert domains_got == ["github.com"]
