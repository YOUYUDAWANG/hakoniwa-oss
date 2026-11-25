"""手机箱庭配套后端单测：传感器路由装饰器修复、跨端播放接力接口与手机无禁区传感器静默进料。"""

from __future__ import annotations

from datetime import date

import pytest
from starlette.testclient import TestClient

from hakoniwa import events, server
from hakoniwa.auth import create_key
from hakoniwa.seal import Sealer


@pytest.mark.asyncio(loop_scope="session")
async def test_overland_and_apple_pay_routes_work_with_bearer_write_key(pool, clean, settings):
    async with pool.acquire() as conn:
        write_key = await create_key(conn, "iphone-shortcut", ["write"])
        read_key = await create_key(conn, "readonly-probe", ["read"])

    app = server.build_app(settings.model_copy(update={"dev_owner": False, "background_loops": False}))
    with TestClient(app, client=("127.0.0.1", 5000)) as tc:
        overland_payload = {
            "locations": [
                {
                    "type": "Feature",
                    "geometry": {"type": "Point", "coordinates": [139.7005, 35.6895]},
                    "properties": {"timestamp": "2026-11-19T08:15:00+09:00", "speed": 1.2},
                }
            ]
        }
        r_forbidden = tc.post(
            "/api/gps/overland",
            json=overland_payload,
            headers={"Authorization": f"Bearer {read_key}"},
        )
        assert r_forbidden.status_code == 403

        r_gps = tc.post(
            "/api/gps/overland",
            json=overland_payload,
            headers={"Authorization": f"Bearer {write_key}"},
        )
        assert r_gps.status_code == 200, r_gps.text
        assert r_gps.json()["imported"] == 1

        apple_pay_payload = {
            "merchant": "便利店",
            "card": "Suica",
            "amount": "580",
            "currency": "JPY",
            "occurred_at": "2026-11-19T08:20:00+09:00",
        }
        r_pay = tc.post(
            "/api/connectors/apple-pay",
            json=apple_pay_payload,
            headers={"Authorization": f"Bearer {write_key}"},
        )
        assert r_pay.status_code == 200, r_pay.text
        assert r_pay.json()["imported"] == 1

        # 无坐标 + 金额为空的 PASMO定期券 刷闸机：自动从同时间窗 gps_points 补坐标和站名入 transit_taps
        pass_tap_payload = {
            "events": [
                {
                    "ext_id": "ap:e2e-pass-tap",
                    "merchant": "",
                    "card": "PASMO定期券",
                    "amount": "",
                    "currency": "JPY",
                    "occurred_at": "2026-11-19T08:15:05+09:00",
                }
            ]
        }
        r_tap = tc.post(
            "/api/connectors/apple-pay",
            json=pass_tap_payload,
            headers={"Authorization": f"Bearer {write_key}"},
        )
        assert r_tap.status_code == 200, r_tap.text
        assert r_tap.json() == {"imported": 0, "skipped": 0, "taps": 1}

        # 20 分钟后在涩谷站出站：自动与进站配对算价并同步写入 transit_taps 与 transactions
        r_gps2 = tc.post(
            "/api/gps/overland",
            json={
                "locations": [
                    {
                        "type": "Feature",
                        "geometry": {"type": "Point", "coordinates": [139.7016, 35.6580]},
                        "properties": {"timestamp": "2026-11-19T08:35:00+09:00", "speed": 1.0},
                    }
                ]
            },
            headers={"Authorization": f"Bearer {write_key}"},
        )
        assert r_gps2.status_code == 200, r_gps2.text
        r_exit = tc.post(
            "/api/connectors/apple-pay",
            json={
                "events": [
                    {
                        "ext_id": "ap:e2e-pass-exit",
                        "merchant": "",
                        "card": "PASMO定期券",
                        "amount": "",
                        "currency": "JPY",
                        "occurred_at": "2026-11-19T08:35:05+09:00",
                    }
                ]
            },
            headers={"Authorization": f"Bearer {write_key}"},
        )
        assert r_exit.status_code == 200, r_exit.text
        assert r_exit.json() == {"imported": 1, "skipped": 0, "taps": 1}

    async with pool.acquire() as conn:
        aud_rows = await conn.fetch("SELECT action, params FROM audit_log ORDER BY id")
        actions = [r["action"] for r in aud_rows]
        tap_row = await conn.fetchrow("SELECT card, station_name, payload_sealed FROM transit_taps WHERE ext_id = 'ap:e2e-pass-tap'")
        exit_row = await conn.fetchrow("SELECT card, merchant, amount, station_name FROM transit_taps WHERE ext_id = 'ap:e2e-pass-exit'")
        tx_row = await conn.fetchrow("SELECT amount, category, merchant FROM transactions WHERE ext_id = 'ap:e2e-pass-exit'")
    assert "apple_pay_ingest" in actions
    assert not any("overland" in a for a in actions)
    assert tap_row is not None and tap_row["card"] == "PASMO定期券" and tap_row["station_name"] != ""
    assert exit_row is not None and float(exit_row["amount"]) > 0 and "→" in exit_row["merchant"]
    assert tx_row is not None and float(tx_row["amount"]) == float(exit_row["amount"]) and tx_row["category"] == "交通"
    last_ap = [r["params"] for r in aud_rows if r["action"] == "apple_pay_ingest"][-1]
    assert last_ap["has_card"] == 1 and last_ap["has_coord"] == 0 and last_ap["transit_hint"] == 1


@pytest.mark.asyncio(loop_scope="session")
async def test_music_handoff_permissions_roundtrip_and_queue_truncation(pool, clean, settings):
    async with pool.acquire() as conn:
        rw_key = await create_key(conn, "agent-rw", ["read", "write", "sealed"])

    app = server.build_app(settings.model_copy(update={"dev_owner": True, "background_loops": False}))
    with TestClient(app, client=("127.0.0.1", 5000)) as tc:
        # 非 owner（哪怕带完整作用域的 Bearer key）一律 403
        key_headers = {"Authorization": f"Bearer {rw_key}"}
        assert tc.get("/api/music/handoff", headers=key_headers).status_code == 403
        assert tc.post("/api/music/handoff", json={"device": "iphone"}, headers=key_headers).status_code == 403

        # owner 初始读取为空
        r_empty = tc.get("/api/music/handoff")
        assert r_empty.status_code == 200
        assert r_empty.json() == {"handoff": None}

        # 构造 260 首队列（含夹杂非法曲目），当前播放位于第 180 首，验证清洗非法项且完整保留长队列（不截断）
        big_queue = [
            {"id": f"song-{i:03d}", "title": f"Track {i}", "artist": "Band", "duration": 210, "secret": "drop-me"}
            for i in range(260)
        ]
        big_queue.insert(10, {"id": "../bad-path", "title": "Invalid"})
        current_song = {"id": "song-180", "title": "Track 180", "artist": "Band", "duration": 215}

        r_save = tc.post(
            "/api/music/handoff",
            json={
                "device": "desktop",
                "song": current_song,
                "queue": big_queue,
                "queue_index": 181,  # 插入了 1 首非法项后 song-180 在原数组下标 181
                "position": 42.6,
                "duration": 215.0,
                "status": "playing",
                "repeat": "all",
            },
            headers={"Origin": settings.origin},
        )
        assert r_save.status_code == 200, r_save.text
        body = r_save.json()
        assert body["ok"] is True
        saved = body["handoff"]
        assert saved["device"] == "desktop"
        assert saved["song"]["id"] == "song-180"
        assert "secret" not in saved["queue"][0]
        assert len(saved["queue"]) == 260
        assert saved["queue_index"] == 180
        assert saved["queue"][saved["queue_index"]]["id"] == "song-180"
        assert saved["position"] == pytest.approx(42.6)
        assert saved["duration"] == pytest.approx(215.0)
        assert saved["status"] == "playing"
        assert saved["repeat"] == "all"
        assert "T" in saved["updated_at"]

        # 再次 GET 读回一致
        r_get = tc.get("/api/music/handoff")
        assert r_get.status_code == 200
        assert r_get.json()["handoff"] == saved


@pytest.mark.asyncio(loop_scope="session")
async def test_iphone_sensors_ingest_quietly_and_route_cleanly(pool, clean, settings):
    async with pool.acquire() as conn:
        write_key = await create_key(conn, "iphone-agent", ["write"])

    app = server.build_app(settings.model_copy(update={"dev_owner": False, "background_loops": False}))
    batch = [
        {
            "source": "iphone",
            "kind": "photos",
            "external_id": "iph-photos-1",
            "payload": {
                "library": "iphone",
                "items": [
                    {
                        "uuid": "IPHONE-ASSET-001",
                        "taken_at": "2026-11-19T09:10:00+09:00",
                        "kind": "photo",
                        "place": "示例街区",
                        "filename": "IMG_0001.HEIC",
                        "favorite": False,
                    }
                ],
            },
        },
        {
            "source": "iphone",
            "kind": "network_state",
            "external_id": "iph-net-1",
            "payload": {"interface": "wifi", "connected": True},
        },
        {
            "source": "iphone",
            "kind": "reminders",
            "external_id": "iph-rem-1",
            "payload": {"items": [{"id": "r1", "title": "买牛奶", "completed": False}]},
        },
        {
            "source": "iphone",
            "kind": "calendar_events",
            "external_id": "iph-cal-1",
            "payload": {"items": [{"id": "c1", "title": "组会", "start": "2026-11-19T14:00:00+09:00"}]},
        },
        {
            "source": "iphone",
            "kind": "device_state",
            "external_id": "iph-dev-1",
            "payload": {"state": "unlocked"},
        },
    ]

    with TestClient(app, client=("127.0.0.1", 5000)) as tc:
        r = tc.post(
            "/api/ingest",
            json={"events": batch},
            headers={"Authorization": f"Bearer {write_key}"},
        )
        assert r.status_code == 200, r.text
        ingested = r.json()["events"]
        assert len(ingested) == 5 and all(it["created"] is True for it in ingested)

    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        rows = await conn.fetch("SELECT kind, status, urgency FROM events WHERE source='iphone' ORDER BY id")
        assert len(rows) == 5
        # 入库瞬间即为 quiet，绝不误发推送
        assert all(row["urgency"] == "quiet" for row in rows)

    env = events.Env(pool, sealer, settings, None, None, None, lambda: date(2026, 11, 19))
    stats = await events.route_pending(env)
    assert stats["routed"] == 5 and stats["inbox"] == 0 and stats["failed"] == 0 and stats["notified"] == 0

    async with pool.acquire() as conn:
        routed = {
            row["kind"]: (row["status"], row["routed_to"], row["urgency"])
            for row in await conn.fetch("SELECT kind, status, routed_to, urgency FROM events WHERE source='iphone'")
        }
        assert routed == {
            "photos": ("routed", "photo_assets", "quiet"),
            "network_state": ("routed", "iphone:network_state", "quiet"),
            "reminders": ("routed", "iphone:reminders", "quiet"),
            "calendar_events": ("routed", "iphone:calendar_events", "quiet"),
            "device_state": ("routed", "iphone:device_state", "quiet"),
        }
        asset = await conn.fetchrow("SELECT library, place, filename, favorite FROM photo_assets WHERE uuid='IPHONE-ASSET-001'")
        assert asset is not None
        assert asset["library"] == "iphone"
        assert asset["place"].startswith("enc:v1:") and sealer.open(asset["place"]) == "示例街区"
        assert asset["filename"].startswith("enc:v1:") and sealer.open(asset["filename"]) == "IMG_0001.HEIC"


@pytest.mark.asyncio(loop_scope="session")
async def test_space_desk_defer_desktop_pins_roundtrip(pool, clean, settings):
    async with pool.acquire() as conn:
        rw_key = await create_key(conn, "non-owner", ["read", "write"])

    app = server.build_app(settings.model_copy(update={"dev_owner": True, "background_loops": False}))
    with TestClient(app, client=("127.0.0.1", 5000)) as tc:
        assert tc.post(
            "/api/space/desk/defer-desktop",
            json={"item_id": "butler:12", "kind": "butler", "title": "核对账单"},
            headers={"Authorization": f"Bearer {rw_key}"},
        ).status_code == 403

        r1 = tc.post(
            "/api/space/desk/defer-desktop",
            json={"item_id": "butler:12", "kind": "butler", "title": "核对账单", "pinned": True},
            headers={"Origin": settings.origin},
        )
        assert r1.status_code == 200, r1.text
        pins = r1.json()["desktop_pins"]
        assert len(pins) == 1 and pins[0]["id"] == "butler:12" and pins[0]["kind"] == "butler"

        desk = tc.get("/api/space/desk").json()
        assert any(p["id"] == "butler:12" for p in desk.get("desktop_pins") or [])

        r2 = tc.post(
            "/api/space/desk/defer-desktop",
            json={"item_id": "butler:12", "pinned": False},
            headers={"Origin": settings.origin},
        )
        assert r2.status_code == 200 and r2.json()["desktop_pins"] == []
