"""计划阶段 3.2：她查得到照片的信息（用户 11-15「照片都可以读」，ref）：每天几张、在哪拍的，能按地名筛，只有信息没有图。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import httpx
import pytest
from starlette.testclient import TestClient

from hakoniwa import nenrin, photos, server
from hakoniwa.auth import create_key
from hakoniwa.seal import Sealer

from fakes import FakeNenrin
from test_mcp import call


@pytest.mark.asyncio(loop_scope="session")
async def test_photo_days_with_place_filter(pool, clean, settings, monkeypatch):
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    sealer = Sealer(settings.seal_key.get_secret_value())
    base = datetime.now(timezone.utc).replace(hour=3, minute=0, second=0, microsecond=0)
    items = [
        {"uuid": "K-1", "taken_at": (base - timedelta(days=20)).isoformat(), "tz_offset": 32400, "place": "京都市", "kind": "photo", "favorite": True},
        {"uuid": "K-2", "taken_at": (base - timedelta(days=20, hours=-1)).isoformat(), "tz_offset": 32400, "place": "京都市", "kind": "video", "duration": 8},
        {"uuid": "T-1", "taken_at": (base - timedelta(days=5)).isoformat(), "tz_offset": 32400, "place": "台东区", "kind": "photo"},
    ]
    async with pool.acquire() as c:
        await photos.upsert(c, sealer, "macbook", items, "Asia/Tokyo")
        her = await create_key(c, "her", ["read", "sealed", "nijika"])
        reader = await create_key(c, "reader", ["read"])
    with TestClient(server.build_app(settings)) as tc:
        st, out = call(tc, her, "hakoniwa_list", {"collection": "photos"})                  # 不给日期：最近 30 天
        assert st == "ok", out
        assert len(out["days"]) == 2 and out["days"][0]["places"]
        st, kyoto = call(tc, her, "hakoniwa_list", {"collection": "照片", "where": {"place": "京都"}})
        assert len(kyoto["days"]) == 1 and kyoto["days"][0]["count"] == 2 and kyoto["days"][0]["favorites"] == 1
        st, err = call(tc, reader, "hakoniwa_list", {"collection": "photos"})
        assert st == "error" and "sealed" in err                                            # 地名是封存的
