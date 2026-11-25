"""生图模型：设置里读写 model_image 且不回传 Key；助手用已存网关画壁纸。"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import httpx
import pytest
from starlette.testclient import TestClient

from hakoniwa import nenrin, server, space_wallpaper
from hakoniwa.auth import create_key

from fakes import FakeNenrin
from test_space_wallpaper import _choice_script, _image

ROOT = Path(__file__).resolve().parents[1]
SECRET_MARK = "99887766"


def test_images_url_and_wallpaper_args():
    assert space_wallpaper.images_generations_url("https://gw.test/v1") == "https://gw.test/v1/images/generations"
    assert space_wallpaper.images_generations_url("https://gw.test/v1/") == "https://gw.test/v1/images/generations"
    assert space_wallpaper.images_generations_url("https://gw.test") == "https://gw.test/v1/images/generations"
    assert space_wallpaper.images_generations_url("https://gw.test/v1/v1") == "https://gw.test/v1/images/generations"
    assert space_wallpaper.images_generations_url("https://gw.test/v1/images/generations") == "https://gw.test/v1/images/generations"
    assert space_wallpaper.resolve_wallpaper_args(prompt="", size="1536x1024", tokens={"prompt": "雨夜窗边", "size": "1024x1024"}) == ("雨夜窗边", "1024x1024")
    assert space_wallpaper.resolve_wallpaper_args(prompt="晴窗", size="1536x1024", tokens={"prompt": "忽略", "size": "512x512"}) == ("晴窗", "1536x1024")
    assert space_wallpaper.resolve_wallpaper_args(prompt="  ", size="", tokens=None) == ("", "1536x1024")
    assert space_wallpaper.resolve_image_model("gpt-image-1", {"model": "other"}) == "gpt-image-1"
    assert space_wallpaper.resolve_image_model("", {"model": "flux-pro"}) == "flux-pro"
    assert space_wallpaper.resolve_image_model("  ", None) == ""


def test_model_dropdown_lists_filters_and_keeps_typed_names():
    """设置里四个模型框是能打字的下拉：点开列全部、打字就筛、列表里没有的名字照填的用（tests/ui_combo_logic.mjs）。"""
    r = subprocess.run(["node", str(ROOT / "tests/ui_combo_logic.mjs")], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, (r.stdout + r.stderr)[-2000:]


def test_settings_image_picker_stays_in_the_form_without_glass():
    src = (ROOT / "hakoniwa/static/space/settings-models.js").read_text(encoding="utf-8")
    css = (ROOT / "hakoniwa/static/ui/components.css").read_text(encoding="utf-8")
    assert "生图模型（壁纸/配图）" in src
    assert "name: 'model_image'" in src and "model_image: image.value.trim()" in src
    assert "label: '生图模型'" in src and "label: '其他模型'" in src
    # 生图框和另外三个模型框是同一种下拉：能从列表选，也能直接填；不再有单独的「手动填写」切换
    assert "emptyLabel: '未选择'" in src and "imagePick.setOptions(imageGroups(names))" in src
    assert "手动填写" not in src and "datalist" not in src
    assert "if (c.has_key) pullModels({ silent: true })" in src
    assert "api_key: silent ? ''" in src
    block = css.split(".ui-combo-pop {", 1)[1].split(".ui-combo-list {", 1)[0]
    assert "backdrop-filter" not in block
    shell = (ROOT / "hakoniwa/static/space/space-shell.js").read_text(encoding="utf-8")
    # 这台浏览器自己换过的图优先：先看本机，再去取服务端挂的那张（函数后来加了参数和返回值，按现在的写法找）
    fn = shell.split("async function applyHungWallpaper(", 1)[1].split("host.replaceChildren(spaceRoot)", 1)[0]
    assert fn.index("if (savedWallpaper()) return") < fn.index("await fetchServerWallpaper()")


class _Gateway:
    def __init__(self, secret: str, png: bytes):
        self.secret = secret
        self.png = png
        self.mode = "b64"
        self.seen: list[dict] = []
        self.b64 = ""

    def set_png(self, png: bytes) -> None:
        self.png = png
        import base64
        self.b64 = base64.b64encode(png).decode()

    def handler(self, req: httpx.Request) -> httpx.Response:
        body = None
        if req.content:
            try:
                body = json.loads(req.content)
            except json.JSONDecodeError:
                body = None
        auth = req.headers.get("authorization") or ""
        self.seen.append({
            "path": req.url.path,
            "host": req.url.host,
            "auth_ok": auth == f"Bearer {self.secret}",
            "has_auth": bool(auth),
            "body": body,
        })
        if req.url.host == "cdn.test":
            return httpx.Response(200, content=self.png, headers={"content-type": "image/png"})
        if auth != f"Bearer {self.secret}":
            return httpx.Response(401, json={"error": "unauthorized"})
        if req.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [
                {"id": "gpt-4o"}, {"id": "gpt-image-1"}, {"id": "dall-e-3"}, {"id": "flux-pro"},
            ]})
        if req.url.path.endswith("/images/generations"):
            if self.mode == "leak":
                return httpx.Response(500, text=f"upstream failed {self.secret}")
            if self.mode == "b64" and isinstance(body, dict) and "size" in body:
                return httpx.Response(400, json={"error": {"message": "unsupported size"}})
            if self.mode == "url":
                return httpx.Response(200, json={"data": [{"url": "https://cdn.test/w.png"}]})
            return httpx.Response(200, json={"data": [{"b64_json": self.b64}]})
        return httpx.Response(404, json={"error": "missing"})


def _mcp_call(tc: TestClient, key: str, tool: str, args: dict) -> tuple[str, dict | str]:
    resp = tc.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": args}},
        headers={
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
            "Authorization": f"Bearer {key}",
        },
    )
    assert resp.status_code == 200
    assert SECRET_MARK not in resp.text
    res = resp.json().get("result", {})
    text = "".join(c.get("text", "") for c in res.get("content", []))
    if res.get("isError"):
        return "error", text
    return "ok", res.get("structuredContent") or json.loads(text)


def _no_secret(blob: str) -> None:
    assert SECRET_MARK not in blob


@pytest.mark.asyncio(loop_scope="session")
async def test_model_image_roundtrip_hides_the_key_and_wallpaper_uses_it(pool, clean, settings, monkeypatch):
    secret = f"sk-image-{SECRET_MARK}"
    png_a = _image("PNG", (12, 90, 40))
    png_b = _image("PNG", (180, 30, 30))
    gw = _Gateway(secret, png_a)
    gw.set_png(png_a)
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    monkeypatch.setattr(server.state, "llm_transport", httpx.MockTransport(gw.handler), raising=False)
    async with pool.acquire() as conn:
        nijika = await create_key(conn, "agent-host-15-nijika-image", ["nijika"])
    h = {"Origin": settings.origin}
    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True})), client=("127.0.0.1", 5000)) as tc:
        saved = tc.post("/api/butler/config", json={
            "api_key": secret, "base_url": "https://gw.test/v1", "model_deep": "gpt-4o",
            "model_fast": "gpt-4o", "model_image": "gpt-image-1", "enabled": False,
        }, headers=h)
        assert saved.status_code == 200, saved.text
        body = saved.json()
        _no_secret(saved.text)
        assert body["config"]["model_image"] == "gpt-image-1"
        assert body["config"]["has_key"] is True and body["config"]["key_tail"] == SECRET_MARK[-4:]
        assert "api_key" not in body["config"]

        page = tc.get("/api/butler", headers=h)
        assert page.status_code == 200
        _no_secret(page.text)
        assert page.json()["config"]["model_image"] == "gpt-image-1"
        assert page.json()["config"]["key_tail"] == SECRET_MARK[-4:]

        listed = tc.post("/api/butler/models", json={"api_key": "", "base_url": "https://gw.test/v1"}, headers=h)
        assert listed.status_code == 200, listed.text
        _no_secret(listed.text)
        assert listed.json()["models"] == ["dall-e-3", "flux-pro", "gpt-4o", "gpt-image-1"]

        kept = tc.post("/api/butler/config", json={"api_key": "", "model_image": "gpt-image-1"}, headers=h)
        assert kept.status_code == 200
        _no_secret(kept.text)
        assert kept.json()["config"]["key_tail"] == SECRET_MARK[-4:]
        assert kept.json()["config"]["model_image"] == "gpt-image-1"

        async with pool.acquire() as conn:
            sealed = await conn.fetchval("SELECT value FROM settings WHERE key='llm.api_key'")
            stored_model = await conn.fetchval("SELECT value FROM settings WHERE key='llm.model_image'")
            audit = await conn.fetchval("SELECT coalesce(string_agg(params::text || result::text, ' '), '') FROM audit_log")
        assert sealed.startswith("enc:v1:") and SECRET_MARK not in sealed
        assert stored_model == "gpt-image-1"
        _no_secret(audit or "")

        gw.mode = "b64"
        st, out = _mcp_call(tc, nijika, "hakoniwa_nijika_stage", {
            "op": "generate_wallpaper",
            "tokens": {"prompt": "雨夜的窗", "size": "1024x1024", "model": "should-not-use"},
        })
        assert st == "ok" and isinstance(out, dict)
        _no_secret(json.dumps(out, ensure_ascii=False))
        assert out["ok"] is True and out["present"] is True
        assert out["model"] == "gpt-image-1" and out["size"] == "" and out["bytes"] == len(png_a)
        gens = [item for item in gw.seen if item["path"].endswith("/images/generations")]
        assert len(gens) == 2
        assert gens[0]["body"]["size"] == "1024x1024" and gens[0]["body"]["model"] == "gpt-image-1"
        assert gens[0]["body"]["prompt"] == "雨夜的窗" and gens[0]["body"]["n"] == 1
        assert "size" not in gens[1]["body"] and gens[1]["auth_ok"]
        meta = tc.get("/api/space/wallpaper", headers=h).json()
        assert meta["present"] is True and meta["bytes"] == len(png_a)
        assert tc.get("/api/space/wallpaper/image", headers=h).content == png_a
        _choice_script(meta["url"], meta["updated_at"])

        gw.mode = "url"
        gw.set_png(png_b)
        before = len(gw.seen)
        st, out = _mcp_call(tc, nijika, "hakoniwa_nijika_stage", {
            "op": "generate_wallpaper",
            "prompt": "晴窗琉璃",
            "size": "1536x1024",
            "tokens": {"prompt": "不要用这段", "size": "512x512", "model": "ignored-model"},
        })
        assert st == "ok" and out["ok"] is True and out["present"] is True
        assert out["model"] == "gpt-image-1" and out["size"] == "1536x1024" and out["bytes"] == len(png_b)
        fresh = [item for item in gw.seen[before:] if item["path"].endswith("/images/generations")]
        assert len(fresh) == 1 and fresh[0]["body"]["prompt"] == "晴窗琉璃" and fresh[0]["body"]["model"] == "gpt-image-1"
        downloads = [item for item in gw.seen[before:] if item["host"] == "cdn.test"]
        assert len(downloads) == 1 and downloads[0]["has_auth"] is False
        assert tc.get("/api/space/wallpaper/image", headers=h).content == png_b

        cleared = tc.post("/api/butler/config", json={"api_key": "", "model_image": ""}, headers=h)
        assert cleared.status_code == 200 and cleared.json()["config"]["model_image"] == ""
        assert cleared.json()["config"]["key_tail"] == SECRET_MARK[-4:]
        _no_secret(cleared.text)
        st, out = _mcp_call(tc, nijika, "hakoniwa_nijika_stage", {
            "op": "generate_wallpaper",
            "tokens": {"prompt": "还没选模型", "size": "1024x1024"},
        })
        assert st == "ok" and out["ok"] is False
        assert out["error"] == "请先在设置里选生图模型"
        _no_secret(json.dumps(out, ensure_ascii=False))
        assert tc.get("/api/space/wallpaper/image", headers=h).content == png_b

        gw.mode = "leak"
        before = len(gw.seen)
        st, out = _mcp_call(tc, nijika, "hakoniwa_nijika_stage", {
            "op": "generate_wallpaper",
            "tokens": {"prompt": "用这次指定的模型", "model": "flux-pro", "size": "1024x1024"},
        })
        assert st == "ok" and out["ok"] is False
        _no_secret(out["error"])
        assert "生图网关返回 500" in out["error"]
        leaked = [item for item in gw.seen[before:] if item["path"].endswith("/images/generations")]
        assert leaked and leaked[-1]["body"]["model"] == "flux-pro" and leaked[-1]["auth_ok"]
        assert tc.get("/api/space/wallpaper/image", headers=h).content == png_b
        async with pool.acquire() as conn:
            audit = await conn.fetchval("SELECT coalesce(string_agg(params::text || result::text, ' '), '') FROM audit_log")
        _no_secret(audit or "")
