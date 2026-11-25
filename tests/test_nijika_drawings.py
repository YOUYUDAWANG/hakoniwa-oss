"""助手自己画图（2026-11-15，需求说明：「接成工具」）：画好先存，不换壁纸；能列、能看、能挂；一天有上限；钥匙不外露。"""

from __future__ import annotations

import io
import json

import httpx
import pytest
from PIL import Image
from starlette.testclient import TestClient

from hakoniwa import nenrin, nijika_drawings, server, space_wallpaper
from hakoniwa.auth import create_key

from fakes import FakeNenrin
from test_image_model import SECRET_MARK, _Gateway, _mcp_call, _no_secret
from test_space_wallpaper import _image


def test_shrink_keeps_small_images_and_turns_big_png_into_webp(monkeypatch):
    small = _image("PNG", (10, 20, 30))
    assert nijika_drawings.shrink_if_needed(small) == small
    im = Image.effect_noise((256, 256), 90).convert("RGB")
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    big = buf.getvalue()
    monkeypatch.setattr(space_wallpaper, "MAX_BYTES", len(big) - 1)
    out = nijika_drawings.shrink_if_needed(big)
    assert out[:4] == b"RIFF" and out[8:12] == b"WEBP" and len(out) <= len(big) - 1


@pytest.mark.asyncio(loop_scope="session")
async def test_draw_stores_without_touching_wallpaper_then_mount_and_limit(pool, clean, settings, monkeypatch):
    secret = f"sk-image-{SECRET_MARK}"
    png_a = _image("PNG", (40, 120, 200))
    png_b = _image("PNG", (220, 180, 40))
    gw = _Gateway(secret, png_a)
    gw.set_png(png_a)
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    monkeypatch.setattr(server.state, "llm_transport", httpx.MockTransport(gw.handler), raising=False)
    async with pool.acquire() as conn:
        nijika = await create_key(conn, "agent-host-15-nijika-draw", ["nijika"])
        writer = await create_key(conn, "only-write-draw", ["write"])
    h = {"Origin": settings.origin}
    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True})), client=("127.0.0.1", 5000)) as tc:
        saved = tc.post("/api/butler/config", json={
            "api_key": secret, "base_url": "https://gw.test/v1", "model_deep": "gpt-4o",
            "model_fast": "gpt-4o", "model_image": "gpt-image-1", "enabled": False,
        }, headers=h)
        assert saved.status_code == 200, saved.text

        # 只有 write 的钥匙画不了
        st, out = _mcp_call(tc, writer, "hakoniwa_nijika_stage", {"op": "draw", "prompt": "不该画出来"})
        assert st == "error"
        assert not [s for s in gw.seen if s["path"].endswith("/images/generations")]

        # 画一张：存起来，壁纸不动
        gw.mode = "plain"
        st, out = _mcp_call(tc, nijika, "hakoniwa_nijika_stage", {
            "op": "draw", "prompt": "示例街区冬天早晨的窗边", "reason_note": "想换个早晨的壁纸",
        })
        assert st == "ok" and out["ok"] is True, out
        _no_secret(json.dumps(out, ensure_ascii=False))
        first = out["id"]
        assert out["model"] == "gpt-image-1" and out["size"] == "1536x1024" and out["bytes"] == len(png_a)
        assert out["url"] == f"/api/nijika/drawings/{first}/image"
        assert out["prompt"] == "示例街区冬天早晨的窗边" and out["note"] == "想换个早晨的壁纸"
        assert out["today"] == 1 and out["mounted_at"] is None
        gens = [s for s in gw.seen if s["path"].endswith("/images/generations")]
        assert len(gens) == 1 and gens[0]["auth_ok"] and gens[0]["body"]["size"] == "1536x1024"
        assert tc.get("/api/space/wallpaper", headers=h).json()["present"] is False
        assert tc.get(out["url"], headers=h).content == png_a

        async with pool.acquire() as conn:
            stored = await conn.fetchrow("SELECT prompt, note FROM nijika_drawings WHERE id=$1", first)
        assert stored["prompt"].startswith("enc:") and "示例街区" not in stored["prompt"]
        assert stored["note"].startswith("enc:")

        # 第二张，tokens 里给描述
        gw.set_png(png_b)
        st, out = _mcp_call(tc, nijika, "hakoniwa_nijika_stage", {"op": "draw", "tokens": {"prompt": "雨夜", "size": "1024x1024"}})
        assert st == "ok" and out["ok"] is True and out["size"] == "1024x1024"
        second = out["id"]

        st, listed = _mcp_call(tc, nijika, "hakoniwa_nijika_stage", {"op": "drawings"})
        assert st == "ok" and [d["id"] for d in listed["drawings"]] == [second, first]
        assert listed["today"] == 2 and listed["daily_limit"] == nijika_drawings.DAILY_LIMIT
        page = tc.get("/api/nijika/drawings", headers=h)
        assert page.status_code == 200 and [d["id"] for d in page.json()["drawings"]] == [second, first]

        # 挂第一张：壁纸换上它，上一张没有
        st, hung = _mcp_call(tc, nijika, "hakoniwa_nijika_stage", {"op": "mount_drawing", "drawing_id": first})
        assert st == "ok" and hung["ok"] is True and hung["drawing_id"] == first
        assert tc.get("/api/space/wallpaper/image", headers=h).content == png_a
        # 不填编号挂最新那张，原来那张能回退
        st, hung = _mcp_call(tc, nijika, "hakoniwa_nijika_stage", {"op": "mount_drawing"})
        assert st == "ok" and hung["drawing_id"] == second and hung["has_previous"] is True
        assert tc.get("/api/space/wallpaper/image", headers=h).content == png_b
        st, missing = _mcp_call(tc, nijika, "hakoniwa_nijika_stage", {"op": "mount_drawing", "drawing_id": 99999})
        assert st == "ok" and missing["ok"] is False
        assert tc.get("/api/nijika/drawings/99999/image", headers=h).status_code == 404

        # 到了每天上限就不再调网关
        monkeypatch.setattr(nijika_drawings, "DAILY_LIMIT", 2)
        before = len(gw.seen)
        st, out = _mcp_call(tc, nijika, "hakoniwa_nijika_stage", {"op": "draw", "prompt": "第三张"})
        assert st == "ok" and out["ok"] is False and "上限" in out["error"]
        assert len(gw.seen) == before

        # 网关报错时不漏钥匙、不存东西
        monkeypatch.setattr(nijika_drawings, "DAILY_LIMIT", 30)
        gw.mode = "leak"
        st, out = _mcp_call(tc, nijika, "hakoniwa_nijika_stage", {"op": "draw", "prompt": "会失败"})
        assert st == "ok" and out["ok"] is False and "生图网关返回 500" in out["error"]
        _no_secret(out["error"])
        async with pool.acquire() as conn:
            assert await conn.fetchval("SELECT count(*) FROM nijika_drawings") == 2
            audit = await conn.fetchval("SELECT coalesce(string_agg(params::text || result::text, ' '), '') FROM audit_log")
        _no_secret(audit or "")


@pytest.mark.asyncio(loop_scope="session")
async def test_owner_http_mount_drawing(pool, clean, settings):
    """本人在看图画廊点「用作背景」：POST /mount 挂上；钥匙与只读不行。"""
    png = _image("PNG", (11, 22, 33))
    async with pool.acquire() as conn:
        nijika = await create_key(conn, "agent-host-15-nijika-mount-http", ["nijika"])
        writer = await create_key(conn, "only-write-mount-http", ["write"])
        row = await conn.fetchrow(
            """INSERT INTO nijika_drawings (prompt, note, model, size, content_type, image, created_by)
               VALUES ('', '', 'test', '1024x1024', 'image/png', $1, 'test')
               RETURNING id""",
            png,
        )
        did = int(row["id"])
    h = {"Origin": settings.origin}
    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True})), client=("127.0.0.1", 5000)) as tc:
        denied = tc.post(f"/api/nijika/drawings/{did}/mount", headers={"Authorization": f"Bearer {writer}"})
        assert denied.status_code == 403
        still = tc.post(f"/api/nijika/drawings/{did}/mount", headers={"Authorization": f"Bearer {nijika}"})
        assert still.status_code == 403
        assert tc.get("/api/space/wallpaper", headers=h).json()["present"] is False

        hung = tc.post(f"/api/nijika/drawings/{did}/mount", headers=h)
        assert hung.status_code == 200, hung.text
        body = hung.json()
        assert body["ok"] is True and body["drawing_id"] == did
        assert body["url"].startswith("/api/space/wallpaper/image")
        assert tc.get("/api/space/wallpaper/image", headers=h).content == png

        missing = tc.post("/api/nijika/drawings/99999/mount", headers=h)
        assert missing.status_code == 404 and missing.json()["ok"] is False
