"""个人记忆与日页离线归档包导出测试（2026-11-27）。"""

from __future__ import annotations

import io
import json
import zipfile
from datetime import date, datetime, time
from zoneinfo import ZoneInfo

import httpx
import pytest

from hakoniwa import day_page, domains, server, viewer
from hakoniwa.auth import create_key
from hakoniwa.seal import Sealer
from test_auth import FakeSigning, token
from test_daytalk import said

TZ = ZoneInfo("Asia/Tokyo")
DAY = date(2026, 11, 17)


@pytest.mark.asyncio(loop_scope="session")
async def test_offline_archive_export_zip_contains_reader_markdown_and_json_and_blocks_viewer(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    await said(pool, sealer, "想把今天在江之岛看到的夕阳留下来，十年后还能翻出来看。", datetime.combine(DAY, time(17, 20), TZ))
    async with pool.acquire() as c:
        await domains.create(
            c,
            domains.COLLECTIONS["journal"],
            {"on_date": DAY.isoformat(), "body": "傍晚去了江之岛海堤，风很舒服。"},
            sealer,
            "owner:dev",
            "test",
        )
        await domains.create(
            c,
            domains.COLLECTIONS["transactions"],
            {"on_date": DAY.isoformat(), "direction": "支出", "amount": 580, "currency": "JPY", "category": "餐饮", "merchant": "江之岛咖啡", "owner": "个人", "note": "热拿铁"},
            sealer,
            "owner:dev",
            "test",
        )
        await domains.create(
            c,
            domains.COLLECTIONS["transactions"],
            {"on_date": DAY.isoformat(), "direction": "支出", "amount": 48000, "currency": "JPY", "category": "公司经营", "merchant": "卡牌进货", "owner": "公司"},
            sealer,
            "owner:dev",
            "test",
        )
        await domains.create(
            c,
            domains.COLLECTIONS["transactions"],
            {"on_date": DAY.isoformat(), "direction": "支出", "amount": 12000, "currency": "JPY", "category": "人情", "merchant": "帮朋友代买周边", "owner": "个人", "book": "代购"},
            sealer,
            "owner:dev",
            "test",
        )
        view_tok = await viewer.create(c, "guest-archive")
        agent_key = await create_key(c, "butler-archive", ["read", "write", "sealed"])
        await day_page.freeze(c, sealer, settings, DAY, now=datetime(2026, 11, 18, 9, 0, tzinfo=TZ))

    app = server.build_app(settings)
    async with app.router.lifespan_context(app):
        server.state.auth._jwks.get_signing_key_from_jwt = lambda t: FakeSigning()
        owner_headers = {"Cf-Access-Jwt-Assertion": token()}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as ac:
            # 未登录、只读旁观、普通 key 一律拒绝导出个人封存记忆
            assert (await ac.get("/api/archive/export")).status_code == 401
            assert (await ac.get("/api/archive/export", cookies={"hk_view": view_tok})).status_code == 403
            assert (await ac.get("/api/archive/export", headers={"Authorization": f"Bearer {agent_key}"})).status_code == 403

            resp = await ac.get("/api/archive/export", headers=owner_headers)
            assert resp.status_code == 200
            assert resp.headers["content-type"] == "application/zip"
            assert "hakoniwa-archive-" in resp.headers.get("content-disposition", "")

            with zipfile.ZipFile(io.BytesIO(resp.content)) as zf:
                names = set(zf.namelist())
                assert "index.html" in names
                assert "data/archive.json" in names
                assert f"days/{DAY.isoformat()}.md" in names

                reader = zf.read("index.html").decode("utf-8")
                assert "箱庭 · 个人记忆归档" in reader
                assert "江之岛看到的夕阳" in reader

                md = zf.read(f"days/{DAY.isoformat()}.md").decode("utf-8")
                assert "傍晚去了江之岛海堤" in md
                assert "江之岛咖啡" in md
                assert "卡牌进货" not in md  # 公司经营流水绝不混入个人日页归档

                data = json.loads(zf.read("data/archive.json").decode("utf-8"))
                assert data["counts"]["days"] >= 1
                assert any(tx["merchant"] == "江之岛咖啡" and tx["note"] == "热拿铁" for tx in data["personal_transactions"])
                assert not any(tx["merchant"] == "卡牌进货" for tx in data["personal_transactions"])
                assert not any(tx["merchant"] == "帮朋友代买周边" for tx in data["personal_transactions"])
