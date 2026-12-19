"""通用主对话地点地图模块（place_map）与同源瓦片代理单元测试。"""

from __future__ import annotations

import base64
import importlib.util
import json
from datetime import timedelta
from pathlib import Path

import httpx
import pytest

from hakoniwa import chat_interact, clock, http_core, map_tiles, plain_chat, review_footprints
from hakoniwa.auth import Principal
from hakoniwa.seal import Sealer

_TINY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0"
    b"\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _load_turn_blocks():
    p = Path(__file__).resolve().parents[1] / "deploy" / "runtime" / "nijika_turn_blocks.py"
    spec = importlib.util.spec_from_file_location("nijika_turn_blocks_place_map_test", p)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_build_place_map_single_and_multi_places():
    single = chat_interact.build_place_map_card(
        title="东京站丸之内北口",
        subtitle="换乘山手线与丸之内线",
        lat=35.681236,
        lon=139.767125,
        address="东京都千代田区丸之内 1 丁目",
        note="红砖站舍就在眼前",
        tag="车站",
        url="https://www.jreast.co.jp/",
        zoom=16,
    )
    assert single["type"] == "place_map"
    assert single["id"].startswith("map_")
    assert single["show_home"] is True
    assert single["zoom"] == 16.0
    assert len(single["places"]) == 1
    p0 = single["places"][0]
    assert p0["name"] == "东京站丸之内北口"
    assert p0["lat"] == 35.681236
    assert p0["lon"] == 139.767125
    assert p0["primary"] is True
    assert p0["url"] == "https://www.jreast.co.jp/"

    multi = chat_interact.build_place_map_card(
        title="丸之内散步参考",
        places=[
            {"name": "东京站", "lat": 35.681236, "lng": 139.767125, "tag": "主推荐", "primary": True},
            {"name": "皇居外苑", "latitude": 35.6808, "longitude": 139.7564, "note": "步行可达"},
        ],
        show_home=False,
    )
    assert multi["show_home"] is False
    assert len(multi["places"]) == 2
    assert multi["places"][1]["lon"] == 139.7564


@pytest.mark.parametrize(
    "kwargs",
    [
        {},
        {"title": "坏点", "lat": 95, "lon": 139.7},
        {"title": "坏点", "lat": float("nan"), "lon": 139.7},
        {"title": "零点", "lat": 0, "lon": 0},
        {"title": "布尔", "lat": True, "lon": 139.7},
        {"title": "坏缩放", "lat": 35.68, "lon": 139.76, "zoom": 25},
        {"places": [{"name": "", "lat": 35.68, "lon": 139.76}]},
        {"places": [{"name": f"P{i}", "lat": 35.68 + i * 0.001, "lon": 139.76} for i in range(13)]},
    ],
)
def test_build_place_map_rejects_invalid_inputs(kwargs):
    with pytest.raises(ValueError):
        chat_interact.build_place_map_card(**kwargs)


@pytest.mark.asyncio
async def test_nijika_interact_place_map_is_non_blocking_and_flows_to_ops():
    pushed = []

    class _DummyPool:
        class _Ctx:
            async def __aenter__(self):
                return object()

            async def __aexit__(self, *args):
                return False

        def acquire(self):
            return self._Ctx()

    class _DummyState:
        pool = _DummyPool()
        sealer = None
        brain = None

    async def fake_push(_conn, _sealer, _brain, rid, card, *, caller_kind="key"):
        pushed.append((rid, card, caller_kind))
        return card

    async def fake_busy(_conn):
        return 77

    writer = Principal(kind="key", name="agent:nijika", scopes=frozenset({"write"}))
    res = await chat_interact.nijika_interact_op(
        _DummyState(),
        writer,
        op="place_map",
        push_card_fn=fake_push,
        busy_run_fn=fake_busy,
        title="上野公园",
        lat=35.7141,
        lon=139.7741,
        address="东京都台东区上野公园",
    )
    assert res["ok"] is True
    assert "end_turn_reason" not in res
    assert res["card"]["type"] == "place_map"
    assert len(pushed) == 1

    # 说话层不阻塞回归：is_awaiting_user_selection_result 对 place_map 必须为 False
    tb = _load_turn_blocks()
    assert tb.is_awaiting_user_selection_result("hakoniwa_chat_interact", res) is False

    # nijika_ops 正确透出 place_map
    ops = plain_chat.nijika_ops({"inline_cards": [res["card"]]})
    assert any(p.get("type") == "place_map" and p["places"][0]["name"] == "上野公园" for p in ops)

    # 只读权限不可挂载
    reader = Principal(kind="key", name="agent:ro", scopes=frozenset({"read"}))
    with pytest.raises(PermissionError):
        await chat_interact.nijika_interact_op(
            _DummyState(),
            reader,
            op="place_map",
            push_card_fn=fake_push,
            busy_run_fn=fake_busy,
            title="上野公园",
            lat=35.7141,
            lon=139.7741,
        )


@pytest.mark.asyncio
async def test_map_tile_proxy_caching_and_block_detection(monkeypatch, tmp_path):
    monkeypatch.setenv("HAKONIWA_MAP_TILE_CACHE_DIR", str(tmp_path))
    map_tiles.clear_cache_for_tests()
    calls = {"count": 0}

    def handler(req: httpx.Request) -> httpx.Response:
        calls["count"] += 1
        assert "Hakoniwa/" in req.headers.get("user-agent", "")
        assert req.headers.get("referer") == map_tiles.TILE_REFERER
        if req.url.path.endswith("/16/1/1.png"):
            return httpx.Response(200, content=_TINY_PNG, headers={"content-type": "image/png"})
        if req.url.path.endswith("/16/2/2.png"):
            return httpx.Response(
                200,
                content=_TINY_PNG,
                headers={"content-type": "image/png", "x-blocked": "No referer sent."},
            )
        return httpx.Response(503, text="upstream down")

    monkeypatch.setattr(http_core.state, "map_tile_transport", httpx.MockTransport(handler), raising=False)

    # 1. 合法瓦片命中上游并写入缓存
    b1 = await map_tiles.fetch_tile_bytes(16, 1, 1)
    assert b1 == _TINY_PNG
    assert calls["count"] == 1
    b2 = await map_tiles.fetch_tile_bytes(16, 1, 1)
    assert b2 == _TINY_PNG
    assert calls["count"] == 1  # 二次命中内存缓存

    # 2. 上游带 x-blocked 必须拒收返回 None，绝不伪装真底图
    assert await map_tiles.fetch_tile_bytes(16, 2, 2) is None
    # 3. 上游 503 返回 None
    assert await map_tiles.fetch_tile_bytes(16, 3, 3) is None


@pytest.mark.asyncio
async def test_home_ref_prefers_saved_home_without_address(monkeypatch):
    sealer = Sealer(base64.b64encode(b"place-map-test-key-32-bytes-long").decode())

    class _FakeConn:
        def __init__(self, payload: str | None):
            self.payload = payload

        async def fetchval(self, _sql, _key):
            return self.payload

    class _FakePool:
        def __init__(self, payload: str | None):
            self.payload = payload

        class _Ctx:
            def __init__(self, conn):
                self.conn = conn

            async def __aenter__(self):
                return self.conn

            async def __aexit__(self, *args):
                return False

        def acquire(self):
            return self._Ctx(_FakeConn(self.payload))

    # 含正式家档案（含真实地址与别名），接口仅允许返回 label="家" + lat/lon
    sealed_anchors = sealer.seal(
        '[{"id":"home","name":"家","lat":35.69,"lon":139.68,"radius_m":65,"is_home":true,'
        '"address":"东京都测试区私密门牌1-2-3","aliases":["老住址"]}]'
    )
    monkeypatch.setattr(http_core.state, "pool", _FakePool(sealed_anchors), raising=False)
    monkeypatch.setattr(http_core.state, "sealer", sealer, raising=False)

    owner = Principal(kind="owner", name="owner", scopes=frozenset({"read", "write", "sealed"}))
    resp = await map_tiles.api_home_ref(None, owner)  # type: ignore[arg-type]
    assert resp.status_code == 200
    body = resp.body.decode("utf-8")
    parsed = json.loads(body)
    assert parsed == {"available": True, "label": "家", "lat": 35.69, "lon": 139.68}
    assert "私密门牌" not in body
    assert "老住址" not in body
    assert "address" not in body
    assert resp.headers.get("cache-control") == "no-store"


@pytest.mark.asyncio(loop_scope="session")
async def test_home_ref_uses_only_consistent_stays_inside_home_fence(pool, clean, settings, monkeypatch):
    sealer = Sealer(settings.seal_key.get_secret_value())
    monkeypatch.setattr(http_core.state, "pool", pool, raising=False)
    monkeypatch.setattr(http_core.state, "sealer", sealer, raising=False)
    owner = Principal(kind="owner", name="owner", scopes=frozenset({"read", "write", "sealed"}))

    async def read():
        response = await map_tiles.api_home_ref(None, owner)
        assert response.headers["cache-control"] == "no-store"
        return json.loads(response.body)

    async def stay(days, lat, label="家", accuracy=15):
        start = clock.now() - timedelta(days=days)
        async with pool.acquire() as conn:
            for minute, state in [(0, "enter"), (70, "exit")]:
                await conn.execute(
                    """INSERT INTO events(source,kind,hash,occurred_at,actor,payload)
                       VALUES ('iphone','geofence_transition',$1,$2,'owner',$3)""",
                    f"{days}-{state}", start + timedelta(minutes=minute),
                    sealer.seal(json.dumps(dict(state=state, detail=label))))
            for minute, offset in [(0, 0.002), (10, 0), (30, 0.00001), (55, -0.00001), (70, -0.002)]:
                await conn.execute(
                    "INSERT INTO gps_points(recorded_at,payload_sealed) VALUES($1,$2)",
                    start + timedelta(minutes=minute), sealer.seal(json.dumps(
                        dict(lat=lat + offset, lon=139.71452, acc=accuracy, speed=0))))

    async with pool.acquire() as conn:
        await review_footprints.save_place_anchor(conn, sealer, dict(name="学校", lat=35.71, lon=139.72))
    await stay(7, 35.69001, label="学校")
    await stay(6, 35.69001, accuracy=400)
    await stay(5, 35.69001)
    assert await read() == {"available": False}
    await stay(4, 35.69002)
    assert await read() == {"available": True, "label": "家附近", "estimated": True, "lat": 35.69, "lon": 139.7145}
    async with pool.acquire() as conn:
        anchors = await review_footprints.load_place_anchors(conn, sealer)
        assert [a["name"] for a in anchors] == ["学校"]
    await stay(3, 35.74)
    assert await read() == {"available": False}
    async with pool.acquire() as conn:
        await review_footprints.save_place_anchor(conn, sealer, dict(name="家", lat=35.66, lon=139.8))
    assert await read() == {"available": True, "label": "家", "lat": 35.66, "lon": 139.8}


@pytest.mark.asyncio
async def test_map_tile_route_rejects_out_of_range_coords():
    class _Req:
        def __init__(self, params):
            self.path_params = params

    owner = Principal(kind="owner", name="owner", scopes=frozenset({"read"}))
    r1 = await map_tiles.api_map_tile(_Req({"z": 25, "x": 0, "y": 0}), owner)  # type: ignore[arg-type]
    assert r1.status_code == 400
    r2 = await map_tiles.api_map_tile(_Req({"z": 3, "x": 9, "y": 0}), owner)  # type: ignore[arg-type]
    assert r2.status_code == 400


def test_sanctuary_strict_csp_unchanged():
    """物理红线回归：绝不放松自留地沙盒 STRICT_SRCDOC_CSP。"""
    src = (Path(__file__).resolve().parents[1] / "hakoniwa" / "static" / "space" / "sanctuary-view.js").read_text(encoding="utf-8")
    assert (
        'const STRICT_SRCDOC_CSP = "default-src \'none\'; style-src \'unsafe-inline\'; script-src \'unsafe-inline\'; img-src data: blob:; font-src data:; connect-src \'none\';";'
        in src
    )
