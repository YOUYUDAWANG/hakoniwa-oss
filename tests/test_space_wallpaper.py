"""新空间壁纸：虹夏能挂一张图，再写盖掉上一张并留着可回退；
用户这台浏览器自己换的图优先；用户能一键回到默认图；没有 nijika 作用域的身份写不了。
"""

from __future__ import annotations

import asyncio
import base64
from datetime import datetime
import io
import os
from pathlib import Path
import subprocess

import pytest
from PIL import Image
from starlette.testclient import TestClient

from hakoniwa import server, space_wallpaper
from hakoniwa.auth import Principal, create_key

ROOT = Path(__file__).resolve().parents[1]
CHOICE = ROOT / "hakoniwa" / "static" / "space" / "wallpaper-choice.js"
SHELL = ROOT / "hakoniwa" / "static" / "space" / "space-shell.js"
PICKER = ROOT / "hakoniwa" / "static" / "space" / "wallpaper-picker.js"
FX = ROOT / "hakoniwa" / "static" / "space" / "stage-fx.js"


def _image(fmt: str, color: tuple[int, int, int]) -> bytes:
    im = Image.new("RGB", (8, 8), color)
    buf = io.BytesIO()
    im.save(buf, format=fmt)
    return buf.getvalue()


def _choice_script(url: str, rev: str) -> None:
    script = r"""
import { pathToFileURL } from 'node:url';
const { chooseWallpaper } = await import(pathToFileURL(process.env.WALL_MOD).href);
const url = process.env.WALL_URL;
const rev = process.env.WALL_REV;
const local = '/static/nijika/os_wall_artist_rella_sunlit_window.webp';
const own = chooseWallpaper({ local, serverUrl: url, serverRevision: rev, dismissedRevision: '' });
if (own.kind !== 'local' || own.src !== local) {
  console.error('local should win', JSON.stringify(own));
  process.exit(2);
}
const hung = chooseWallpaper({ local: '', serverUrl: url, serverRevision: rev, dismissedRevision: '' });
if (hung.kind !== 'server' || hung.src !== url) {
  console.error('server image should show', JSON.stringify(hung));
  process.exit(3);
}
const back = chooseWallpaper({ local: '', serverUrl: url, serverRevision: rev, dismissedRevision: rev });
if (back.kind !== 'default' || back.src !== '') {
  console.error('dismiss should return to default', JSON.stringify(back));
  process.exit(4);
}
const none = chooseWallpaper({ local: '', serverUrl: '', serverRevision: '', dismissedRevision: '' });
if (none.kind !== 'default' || none.src !== '') {
  console.error('empty server should be default', JSON.stringify(none));
  process.exit(5);
}
"""
    env = dict(os.environ)
    env["WALL_MOD"] = str(CHOICE)
    env["WALL_URL"] = url
    env["WALL_REV"] = rev
    r = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True, timeout=30, env=env)
    assert r.returncode == 0, r.stdout + r.stderr


def test_only_a_nijika_key_may_write():
    assert space_wallpaper.is_nijika_writer(Principal("key", "wsl-nijika", frozenset({"nijika"})))
    assert space_wallpaper.is_nijika_writer(Principal("key", "wsl-nijika", frozenset({"nijika", "write"})))
    assert not space_wallpaper.is_nijika_writer(Principal("key", "ext-agent", frozenset({"write"})))
    assert not space_wallpaper.is_nijika_writer(Principal("key", "reader", frozenset({"read"})))
    assert not space_wallpaper.is_nijika_writer(Principal("key", "worker", frozenset({"read", "write", "sealed"})))
    owner = Principal("owner", "dev", frozenset({"read", "write", "sealed", "mail", "nijika"}), via="dev")
    assert space_wallpaper.is_nijika_writer(owner)


def test_image_must_be_jpeg_png_or_webp_within_4mb():
    png = _image("PNG", (12, 34, 56))
    jpeg = _image("JPEG", (80, 20, 20))
    webp = _image("WEBP", (20, 80, 40))
    assert space_wallpaper.validate_image(png) == "image/png"
    assert space_wallpaper.validate_image(jpeg) == "image/jpeg"
    assert space_wallpaper.validate_image(webp) == "image/webp"
    with pytest.raises(space_wallpaper.WallpaperError):
        space_wallpaper.validate_image(b"")
    with pytest.raises(space_wallpaper.WallpaperError):
        space_wallpaper.validate_image(b"GIF89a" + b"\x00" * 16)
    with pytest.raises(space_wallpaper.WallpaperError):
        space_wallpaper.validate_image(b"<html>not a picture</html>")
    with pytest.raises(space_wallpaper.WallpaperError):
        space_wallpaper.validate_image(b"\xff\xd8\xffnot-really-a-jpeg")
    with pytest.raises(space_wallpaper.WallpaperError) as big:
        space_wallpaper.validate_image(b"\xff\xd8\xff" + b"\x00" * space_wallpaper.MAX_BYTES)
    assert big.value.status == 413


def test_local_wallpaper_wins_then_server_then_default():
    r = subprocess.run(["node", str(Path(__file__).parent / "space_wallpaper_choice_check.mjs")], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stdout + r.stderr


def test_shell_applies_server_wallpaper_without_reload_or_stopping_music():
    shell = SHELL.read_text(encoding="utf-8")
    picker = PICKER.read_text(encoding="utf-8")
    fx = FX.read_text(encoding="utf-8")
    assert "initialWallpaper: savedWallpaper()" in shell
    assert "applyHungWallpaper();" in shell
    assert "wallpaper_patch" in shell and "clearDismiss" in shell
    assert "location.reload" not in shell and "musicPlayer.pause" not in shell and "musicPlayer.stop" not in shell
    fn = shell.split("async function applyHungWallpaper(", 1)[1].split("host.replaceChildren(spaceRoot)", 1)[0]
    assert fn.index("if (savedWallpaper()) return") < fn.index("await fetchServerWallpaper()")
    assert "chooseWallpaper(" in fn and "serverRevision: remote?.updatedAt" in fn
    assert "choice.kind === 'server'" in fn and "backdrop.applyWallpaper(choice.src)" in fn
    assert "musicPlayer" not in fn and "reload" not in fn and "pause(" not in fn
    gallery = shell.split("galleryInstance ||= pickMod('gallery').createGalleryView({", 1)[1].split("galleryInstance.reveal()", 1)[0]
    click = gallery.split("onPick:", 1)[1].split("onPresenceChange:", 1)[0]
    assert click.index("wallpaperApplyGen += 1") < click.index("backdrop.applyWallpaper(src)")
    assert "postureId === 'gallery'" in shell
    fetch = picker.split("export async function fetchServerWallpaper()", 1)[1].split("function isServerSrc", 1)[0]
    assert "setItem" not in fetch
    assert "resetVisibleWallpaper(visible" in picker
    assert "post('/api/space/wallpaper/clear?" in CHOICE.read_text(encoding="utf-8")
    assert "localStorage.removeItem(WALLPAPER_KEY)" in picker
    assert "rememberDismissed" in picker and "clearDismissed" in picker
    assert "换回默认的晴窗" in picker
    assert "用作背景" in picker and "她画的" in picker
    assert "drawings/${item.id}/mount" in picker
    assert "location.reload" not in picker
    body = fx.split("applyWallpaper(src) {", 1)[1].split("getWallpaper:", 1)[0]
    assert "showWallpaper" in body and "localStorage" not in body and "pause" not in body


@pytest.mark.asyncio(loop_scope="session")
async def test_nijika_overwrite_keeps_previous_and_a_browser_without_local_wallpaper_sees_it(pool, clean, settings):
    webp = _image("WEBP", (30, 90, 40))
    jpeg = _image("JPEG", (180, 40, 40))
    async with pool.acquire() as c:
        nijika = await create_key(c, "wsl-nijika", ["nijika"])
    app = server.build_app(settings.model_copy(update={"dev_owner": True}))
    auth = {"Authorization": f"Bearer {nijika}"}
    with TestClient(app, client=("127.0.0.1", 5000)) as tc:
        empty = tc.get("/api/space/wallpaper")
        assert empty.status_code == 200 and empty.json()["present"] is False
        assert tc.get("/api/space/wallpaper/image").status_code == 404

        first = tc.post("/api/space/wallpaper", content=webp, headers=auth | {"Content-Type": "image/webp"})
        assert first.status_code == 200, first.text
        body = first.json()
        assert body["has_previous"] is False and body["content_type"] == "image/webp"
        assert body["updated_at"] and body["bytes"] == len(webp)
        seen = tc.get("/api/space/wallpaper/image")
        assert seen.status_code == 200 and seen.content == webp
        assert seen.headers["content-type"].startswith("image/webp")
        assert seen.headers["x-content-type-options"] == "nosniff"
        meta = tc.get("/api/space/wallpaper").json()
        assert meta["present"] is True and meta["url"] == body["url"] and meta["updated_at"] == body["updated_at"]
        assert "previous" not in meta and b"RIFF" not in tc.get("/api/space/wallpaper").content
        _choice_script(meta["url"], meta["updated_at"])
        assert tc.post("/api/space/wallpaper/rollback", headers=auth).status_code == 409

        packed = base64.b64encode(jpeg).decode()
        second = tc.post("/api/space/wallpaper", json={"image_base64": f"data:image/jpeg;base64,{packed}"}, headers=auth)
        assert second.status_code == 200, second.text
        assert second.json()["has_previous"] is True and second.json()["content_type"] == "image/jpeg"
        assert datetime.fromisoformat(second.json()["updated_at"]) >= datetime.fromisoformat(body["updated_at"])
        assert tc.get("/api/space/wallpaper/image", headers=auth).content == jpeg
        async with pool.acquire() as c:
            row = await c.fetchrow("SELECT image, blob_key, previous_image, previous_blob_key, content_type, previous_content_type, updated_at FROM space_wallpaper WHERE id = 1")
        from hakoniwa import blobstore
        from hakoniwa.seal import Sealer
        sealer = Sealer(settings.seal_key.get_secret_value())
        assert row["image"] is None and row["previous_image"] is None
        assert blobstore.get(row["blob_key"], "space_wallpaper", sealer=sealer, blob_dir=settings.blob_dir) == jpeg
        assert blobstore.get(row["previous_blob_key"], "space_wallpaper", sealer=sealer, blob_dir=settings.blob_dir) == webp
        assert row["content_type"] == "image/jpeg" and row["previous_content_type"] == "image/webp"
        assert row["updated_at"] is not None

        bad = tc.post("/api/space/wallpaper", content=b"GIF89a" + b"\x00" * 8, headers=auth | {"Content-Type": "image/gif"})
        assert bad.status_code == 400
        huge = tc.post("/api/space/wallpaper", content=b"\xff\xd8\xff" + b"\x00" * space_wallpaper.MAX_BYTES, headers=auth | {"Content-Type": "image/jpeg"})
        assert huge.status_code == 413
        assert tc.get("/api/space/wallpaper/image").content == jpeg

        back = tc.post("/api/space/wallpaper/rollback", headers=auth)
        assert back.status_code == 200, back.text
        assert back.json()["present"] is True and back.json()["content_type"] == "image/webp"
        assert tc.get("/api/space/wallpaper/image").content == webp
        async with pool.acquire() as c:
            row = await c.fetchrow("SELECT image, blob_key, previous_image, previous_blob_key FROM space_wallpaper WHERE id = 1")
        assert blobstore.get(row["blob_key"], "space_wallpaper", sealer=sealer, blob_dir=settings.blob_dir) == webp
        assert row["previous_image"] is None and row["previous_blob_key"] is None
        again = tc.post("/api/space/wallpaper/rollback", headers=auth)
        assert again.status_code == 409
        assert tc.get("/api/space/wallpaper/image").content == webp


@pytest.mark.asyncio(loop_scope="session")
async def test_owner_returns_to_the_default_image(pool, clean, settings):
    png = _image("PNG", (10, 20, 30))
    async with pool.acquire() as c:
        nijika = await create_key(c, "wsl-nijika-clear", ["nijika"])
        writer = await create_key(c, "ext-clear", ["write"])
    app = server.build_app(settings.model_copy(update={"dev_owner": True}))
    auth = {"Authorization": f"Bearer {nijika}"}
    with TestClient(app, client=("127.0.0.1", 5000)) as tc:
        put = tc.post("/api/space/wallpaper", content=png, headers=auth | {"Content-Type": "image/png"})
        assert put.status_code == 200, put.text
        assert tc.get("/api/space/wallpaper/image").content == png
        denied = tc.post("/api/space/wallpaper/clear", headers={"Authorization": f"Bearer {writer}"})
        assert denied.status_code == 403
        still = tc.post("/api/space/wallpaper/clear", headers=auth)
        assert still.status_code == 403
        assert tc.get("/api/space/wallpaper/image").content == png

        old = put.json()["updated_at"]
        newer = _image("PNG", (50, 70, 90))
        current = tc.post("/api/space/wallpaper", content=newer, headers=auth | {"Content-Type": "image/png"})
        assert current.status_code == 200, current.text
        malformed = tc.post("/api/space/wallpaper/clear", params={"expected": ""})
        assert malformed.status_code == 400
        stale = tc.post("/api/space/wallpaper/clear", params={"expected": old})
        assert stale.status_code == 409, stale.text
        assert tc.get("/api/space/wallpaper/image").content == newer
        async with pool.acquire() as c:
            assert await c.fetchval("SELECT previous_updated_at FROM space_wallpaper WHERE id = 1") == datetime.fromisoformat(old)

        cleared = tc.post("/api/space/wallpaper/clear", params={"expected": current.json()["updated_at"]})
        assert cleared.status_code == 200, cleared.text
        assert cleared.json()["present"] is False and cleared.json()["url"] == ""
        meta = tc.get("/api/space/wallpaper")
        assert meta.status_code == 200 and meta.json()["present"] is False
        assert tc.get("/api/space/wallpaper/image").status_code == 404
        async with pool.acquire() as c:
            row = await c.fetchrow("SELECT image, previous_image FROM space_wallpaper WHERE id = 1")
        assert row["image"] is None and row["previous_image"] is None
        assert tc.post("/api/space/wallpaper/rollback", headers=auth).status_code == 409


@pytest.mark.asyncio(loop_scope="session")
async def test_non_nijika_cannot_write(pool, clean, settings):
    png = _image("PNG", (1, 2, 3))
    other = _image("PNG", (9, 9, 9))
    async with pool.acquire() as c:
        nijika = await create_key(c, "wsl-nijika-guard", ["nijika"])
        writer = await create_key(c, "ext-agent", ["write"])
        reader = await create_key(c, "ro-only", ["read"])
    app = server.build_app(settings.model_copy(update={"dev_owner": True}))
    auth = {"Authorization": f"Bearer {nijika}"}
    with TestClient(app, client=("127.0.0.1", 5000)) as tc:
        put = tc.post("/api/space/wallpaper", content=png, headers=auth | {"Content-Type": "image/png"})
        assert put.status_code == 200, put.text
        for headers in (
            {"Authorization": f"Bearer {writer}", "Content-Type": "image/png"},
            {"Authorization": f"Bearer {reader}", "Content-Type": "image/png"},
        ):
            denied = tc.post("/api/space/wallpaper", content=other, headers=headers)
            assert denied.status_code == 403
        bogus = tc.post("/api/space/wallpaper", content=other, headers={"Authorization": "Bearer hk_not_a_real_key", "Content-Type": "image/png"})
        assert bogus.status_code == 401
        rolled = tc.post("/api/space/wallpaper/rollback", headers={"Authorization": f"Bearer {writer}"})
        assert rolled.status_code == 403
        assert tc.get("/api/space/wallpaper/image").content == png
        async with pool.acquire() as c:
            row = await c.fetchrow("SELECT image, blob_key, previous_image, previous_blob_key FROM space_wallpaper WHERE id = 1")
        from hakoniwa import blobstore
        from hakoniwa.seal import Sealer
        sealer = Sealer(settings.seal_key.get_secret_value())
        assert blobstore.get(row["blob_key"], "space_wallpaper", sealer=sealer, blob_dir=settings.blob_dir) == png
        assert row["previous_image"] is None and row["previous_blob_key"] is None


@pytest.mark.asyncio(loop_scope="session")
async def test_overlapping_writes_keep_a_consistent_previous(pool, clean):
    first = _image("PNG", (11, 22, 33))
    second = _image("PNG", (44, 55, 66))

    async def go(raw: bytes) -> None:
        async with pool.acquire() as conn:
            await space_wallpaper.put_image(conn, raw, actor="key:wsl-nijika")

    await asyncio.gather(go(first), go(second))
    async with pool.acquire() as conn:
        row = await conn.fetchrow("SELECT image, previous_image FROM space_wallpaper WHERE id = 1")
    current, previous = bytes(row["image"]), bytes(row["previous_image"])
    assert current in (first, second)
    assert previous in (first, second)
    assert current != previous


@pytest.mark.asyncio(loop_scope="session")
async def test_wallpaper_write_publishes_wallpaper_patch(pool, clean, settings):
    """虹夏换壁纸要进 /api/space/stream 的 wallpaper_patch，开着的页面才能马上贴上（ref）。"""
    from hakoniwa import streams

    png = _image("PNG", (12, 34, 56))
    async with pool.acquire() as c:
        nijika = await create_key(c, "wsl-nijika-stream", ["nijika"])
    app = server.build_app(settings.model_copy(update={"dev_owner": True}))
    auth = {"Authorization": f"Bearer {nijika}"}
    streams.clear_space_events()
    with TestClient(app, client=("127.0.0.1", 5000)) as tc:
        put = tc.post("/api/space/wallpaper", content=png, headers=auth | {"Content-Type": "image/png"})
        assert put.status_code == 200, put.text
    evs = [e for e in streams.recent_space_events(limit=20) if e["event"] == "wallpaper_patch"]
    assert evs, "换壁纸后应广播 wallpaper_patch"
    data = evs[-1]["data"]
    assert data.get("url")
    assert data.get("present") is True


@pytest.mark.asyncio
@pytest.mark.parametrize("result", ["read-timeout", "write-timeout", 502, 524])
async def test_image_request_with_unknown_outcome_is_sent_only_once(result):
    import httpx

    requests = []

    def gateway(request):
        requests.append(request)
        if result == "read-timeout":
            raise httpx.ReadTimeout("response lost", request=request)
        if result == "write-timeout":
            raise httpx.WriteTimeout("request may be partially sent", request=request)
        return httpx.Response(result, text="gateway lost the response")

    with pytest.raises(space_wallpaper.WallpaperError):
        await space_wallpaper.generate_image(
            base_url="https://gateway.test/v1", api_key="", model="image",
            prompt="a picture", size="", transport=httpx.MockTransport(gateway),
        )
    assert len(requests) == 1


@pytest.mark.asyncio
async def test_image_request_retries_when_connection_was_never_established():
    import httpx

    calls = 0

    def gateway(request):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise httpx.ConnectTimeout("no connection", request=request)
        encoded = base64.b64encode(b"image-bytes").decode()
        return httpx.Response(200, json={"data": [{"b64_json": encoded}]})

    image = await space_wallpaper.generate_image(
        base_url="https://gateway.test/v1", api_key="", model="image",
        prompt="a picture", size="", transport=httpx.MockTransport(gateway),
    )
    assert image.raw == b"image-bytes"
    assert calls == 2
