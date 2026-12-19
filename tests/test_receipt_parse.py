"""小票与支付截图一键识图填表（POST /api/finance/parse-receipt）单元测试。"""

from __future__ import annotations

import base64
import io
import json
from datetime import date

import httpx
import pytest
from PIL import Image

from hakoniwa import server, viewer
from hakoniwa.auth import create_key
from test_auth import FakeSigning, token
from test_butler import FakeLLM, make_brain


def _sample_png_bytes() -> bytes:
    img = Image.new("RGB", (240, 160), color=(250, 248, 244))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


@pytest.mark.asyncio(loop_scope="session")
async def test_parse_receipt_returns_prefilled_draft_without_auto_writing_transactions(pool, clean, settings):
    llm = FakeLLM([
        json.dumps({
            "merchant": "松屋 高田馬場店",
            "amount": 680,
            "currency": "JPY",
            "direction": "支出",
            "on_date": "2026-11-27",
            "category": "餐饮",
            "book": "个人收支",
            "note": "牛めし並盛・生野菜",
        }, ensure_ascii=False),
        json.dumps({
            "merchant": "ヤマト運輸 宅急便コンパクト",
            "amount": "520",
            "currency": "JPY",
            "direction": "支出",
            "on_date": "2026-11-27",
            "category": "其他",
            "book": "自营煤炉",
            "note": "Mercari 亚克力立牌发货运费",
        }, ensure_ascii=False),
    ])
    brain, _ = await make_brain(pool, settings, llm)
    async with pool.acquire() as c:
        view_tok = await viewer.create(c, "guest-receipt")
        write_only_key = await create_key(c, "butler-write-only", ["read", "write"])
        ios_key = await create_key(c, "hibi-iphone", ["read", "write", "sealed"])

    app = server.build_app(settings)
    async with app.router.lifespan_context(app):
        server.state.auth._jwks.get_signing_key_from_jwt = lambda t: FakeSigning()
        server.state.brain = brain
        owner_headers = {"Cf-Access-Jwt-Assertion": token()}
        png_raw = _sample_png_bytes()
        b64_url = "data:image/png;base64," + base64.b64encode(png_raw).decode("ascii")

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as ac:
            # 1. 未登录、只读访客与仅 write（无 sealed）的普通 agent key 均不可调用
            assert (await ac.post("/api/finance/parse-receipt", json={"image_base64": b64_url})).status_code == 401
            assert (await ac.post("/api/finance/parse-receipt", cookies={"hk_view": view_tok}, json={"image_base64": b64_url})).status_code == 403
            assert (await ac.post("/api/finance/parse-receipt", headers={"Authorization": f"Bearer {write_only_key}"}, json={"image_base64": b64_url})).status_code == 403

            # 2. 网页本人会话：日常餐饮收据 -> 个人收支草稿，且绝不自动写入 transactions
            r1 = await ac.post(
                "/api/finance/parse-receipt",
                headers=owner_headers,
                json={"image_base64": b64_url, "default_book": "个人收支"},
            )
            assert r1.status_code == 200
            d1 = r1.json()["draft"]
            assert d1 == {
                "book": "个人收支",
                "merchant": "松屋 高田馬場店",
                "amount": 680,
                "currency": "JPY",
                "direction": "支出",
                "category": "餐饮",
                "on_date": "2026-11-27",
                "note": "牛めし並盛・生野菜",
            }

            # 3. iPhone / 分享扩展 Bearer write key：multipart 上传，"自营煤炉" 自动归一到库内标准名 "自营生意"
            r2 = await ac.post(
                "/api/finance/parse-receipt",
                headers={"Authorization": f"Bearer {ios_key}"},
                files={"file": ("receipt.png", png_raw, "image/png")},
                data={"default_book": "自营生意"},
            )
            assert r2.status_code == 200
            d2 = r2.json()["draft"]
            assert d2["book"] == "自营生意"
            assert d2["category"] == "公司经营"
            assert d2["amount"] == 520

            async with pool.acquire() as c:
                tx_cnt = await c.fetchval("SELECT count(*) FROM transactions")
                rec_cnt = await c.fetchval("SELECT count(*) FROM document_recognition_attempts WHERE status='done'")
                assert tx_cnt == 0, "识图只填草稿等用户确认，绝不能暗中直接写进流水表"
                assert rec_cnt == 2
