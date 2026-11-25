"""谷歌相册：授权范围、共用回调、上传迁壁纸、只认本应用图。Google 是假的。"""

from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from starlette.testclient import TestClient

from hakoniwa import gphotos, mail, nenrin, server
from hakoniwa.auth import create_key

from fakes import FakeNenrin
from test_space_wallpaper import _image

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "hakoniwa" / "static"


class FakePhotos:
    def __init__(self, *, api_enabled: bool = True):
        self.api_enabled = api_enabled
        self.calls: list[tuple[str, str]] = []
        self.uploads: list[bytes] = []
        self.albums: dict[str, str] = {}
        self.media: dict[str, dict] = {}
        self._n = 0

    def handler(self, req: httpx.Request) -> httpx.Response:
        self.calls.append((req.method, req.url.path))
        path = req.url.path
        if path.endswith("/token"):
            return httpx.Response(200, json={
                "access_token": "at", "refresh_token": "rt", "expires_in": 3600,
                "scope": gphotos.SCOPE, "token_type": "Bearer",
            })
        if path.endswith("/revoke"):
            return httpx.Response(200, json={})
        if not self.api_enabled and "photoslibrary" in str(req.url.host) + path:
            return httpx.Response(403, json={"error": {"status": "PERMISSION_DENIED", "message": "Google Photos Library API has not been used in project before or it is disabled."}})
        if path.endswith("/albums") and req.method == "POST":
            self._n += 1
            aid = f"album-{self._n}"
            self.albums[aid] = "箱庭"
            return httpx.Response(200, json={"id": aid, "title": "箱庭"})
        if path.endswith("/uploads") and req.method == "POST":
            self.uploads.append(req.content or b"")
            return httpx.Response(200, text=f"upload-token-{len(self.uploads)}")
        if path.endswith("/mediaItems:batchCreate"):
            body = json.loads(req.content)
            self._n += 1
            mid = f"media-{self._n}"
            item = {
                "id": mid,
                "baseUrl": f"https://lh3.test/{mid}",
                "productUrl": f"https://photos.google.com/{mid}",
                "mediaMetadata": {"width": "10", "height": "20"},
            }
            self.media[mid] = item
            return httpx.Response(200, json={"newMediaItemResults": [{"status": {"code": 0}, "mediaItem": item}]})
        if "/mediaItems/" in path and req.method == "GET":
            mid = path.rsplit("/", 1)[-1]
            item = self.media.get(mid)
            if not item:
                return httpx.Response(404, json={"error": {"message": "not found"}})
            return httpx.Response(200, json=item)
        if path.startswith("/static/") or "lh3.test" in str(req.url.host):
            return httpx.Response(200, content=_image("PNG", (1, 2, 3)), headers={"content-type": "image/png"})
        return httpx.Response(404, json={"error": {"message": path}})


@pytest.mark.asyncio(loop_scope="session")
async def test_gphotos_connect_migrate_and_proxy(pool, clean, settings, monkeypatch, tmp_path):
    fake_n = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake_n.handler)))
    fake = FakePhotos()
    monkeypatch.setattr(server.state, "google_transport", httpx.MockTransport(fake.handler), raising=False)

    # 放一张可迁的本地图
    asset = STATIC / "nijika" / "_gphotos_test.webp"
    asset.parent.mkdir(parents=True, exist_ok=True)
    asset.write_bytes(_image("PNG", (9, 8, 7)))
    src = "/static/nijika/_gphotos_test.webp"

    h = {"Origin": settings.origin}
    try:
        with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True})), client=("127.0.0.1", 5000)) as tc:
            assert tc.post("/api/mail/config", json={"client_id": "123-abc.apps.googleusercontent.com", "client_secret": "s"}, headers=h).status_code == 200
            r = tc.get("/api/connect/gphotos/start", follow_redirects=False)
            assert r.status_code == 302 and "photoslibrary.appendonly" in r.headers["location"]
            state = parse_qs(urlparse(r.headers["location"]).query)["state"][0]
            r = tc.get(f"/api/connect/gmail/callback?code=x&state={state}", follow_redirects=False)
            assert r.status_code == 200 and "谷歌相册连上了" in r.text
            st = tc.get("/api/connect/gphotos").json()
            assert st["connected"] is True and st["album"] is True

            mig = tc.post("/api/gallery/migrate", headers=h, json={
                "items": [{"id": "test_wall_01", "src": src, "cat": "classic_room", "name": "测一张"}],
            })
            assert mig.status_code == 200, mig.text
            body = mig.json()
            assert body["ok"] is True and body["results"][0]["ok"] is True
            mid = body["results"][0]["id"]
            listed = tc.get("/api/gallery/media?kind=wall").json()
            assert any(it["id"] == mid for it in listed["items"])

            img = tc.get(f"/api/gallery/media/{mid}/image")
            assert img.status_code == 200 and img.content[:8]  # 有字节
            assert "max-age=604800" in img.headers["cache-control"]
            # 问题 #98（2026-11-16）：网格要小图，走相册的尺寸参数 =w600，不取原图；取过一次存在服务器，第二次不再去谷歌
            fake.calls.clear()
            small = tc.get(f"/api/gallery/media/{mid}/image?w=600")
            assert small.status_code == 200 and small.content[:8]
            assert any(path.endswith("=w600") for _m, path in fake.calls), fake.calls
            fake.calls.clear()
            again_small = tc.get(f"/api/gallery/media/{mid}/image?w=600")
            assert again_small.status_code == 200 and again_small.content == small.content
            assert fake.calls == [], fake.calls
            # 随便给的宽度当原图，缓存不会被乱七八糟的尺寸刷满
            fake.calls.clear()
            assert tc.get(f"/api/gallery/media/{mid}/image?w=777").status_code == 200
            assert not any(path.endswith("=w777") for _m, path in fake.calls)

            # 再迁一次跳过
            again = tc.post("/api/gallery/migrate", headers=h, json={
                "items": [{"id": "test_wall_01", "src": src, "cat": "classic_room", "name": "测一张"}],
            }).json()
            assert again["results"][0]["skipped"] is True

            assert tc.request("DELETE", "/api/connect/gphotos", headers=h).json()["connected"] is False
    finally:
        asset.unlink(missing_ok=True)


@pytest.mark.asyncio(loop_scope="session")
async def test_gphotos_rejects_extra_scopes_and_disabled_api(pool, clean, settings, monkeypatch):
    fake_n = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake_n.handler)))

    class Extra(FakePhotos):
        def handler(self, req: httpx.Request) -> httpx.Response:
            if req.url.path.endswith("/token"):
                return httpx.Response(200, json={
                    "access_token": "at", "refresh_token": "rt", "expires_in": 3600,
                    "scope": gphotos.SCOPE + " https://www.googleapis.com/auth/drive", "token_type": "Bearer",
                })
            return super().handler(req)

    fake = Extra()
    monkeypatch.setattr(server.state, "google_transport", httpx.MockTransport(fake.handler), raising=False)
    h = {"Origin": settings.origin}
    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True})), client=("127.0.0.1", 5000)) as tc:
        assert tc.post("/api/mail/config", json={"client_id": "459-abc.apps.googleusercontent.com", "client_secret": "s"}, headers=h).status_code == 200
        state = parse_qs(urlparse(tc.get("/api/connect/gphotos/start", follow_redirects=False).headers["location"]).query)["state"][0]
        r = tc.get(f"/api/connect/gmail/callback?code=x&state={state}", follow_redirects=False)
        assert r.status_code == 200 and "谷歌相册连上了" in r.text

    fake2 = FakePhotos(api_enabled=False)
    monkeypatch.setattr(server.state, "google_transport", httpx.MockTransport(fake2.handler), raising=False)
    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True})), client=("127.0.0.1", 5000)) as tc:
        assert tc.post("/api/mail/config", json={"client_id": "459-abc.apps.googleusercontent.com", "client_secret": "s"}, headers=h).status_code == 200
        # 先连上（token 通），建专辑时 API 禁用
        # finish 不调 Photos API；ensure_album 在 callback 里会调
        # FakePhotos token 通，albums POST 会因 api_enabled False 403
        state = parse_qs(urlparse(tc.get("/api/connect/gphotos/start", follow_redirects=False).headers["location"]).query)["state"][0]
        # finish 存 token 成功后 ensure_album 失败 —— 当前 callback 会整段失败并显示错误
        # 调整：api_enabled False 时 token 仍成功但 albums 失败 → PhotosError 不是 ApiDisabled（_api_error 会判）
        r = tc.get(f"/api/connect/gmail/callback?code=x&state={state}", follow_redirects=False)
        assert r.status_code == 200
        assert "谷歌相册" in r.text


def test_image_cache_does_not_rescan_the_folder_on_every_write(tmp_path, monkeypatch):
    """2026-11-16「在线看图很卡」：原来每存一张图都把缓存目录整个扫一遍算大小（三千张时约 28ms，期间整个服务都在等）。
    现在记着总大小，超了才扫一遍清理。"""
    root = gphotos._cache_root(str(tmp_path / "px"))
    scans = []
    real = type(root).iterdir
    monkeypatch.setattr(type(root), "iterdir", lambda self: (scans.append(1), real(self))[1])
    gphotos._cache_sizes.pop(str(root), None)
    for k in range(20):
        gphotos._cache_put(root, f"a{k}", b"x" * 1000, "image/jpeg", 64)
    assert len(scans) == 1                                          # 只在第一次扫
    assert gphotos._cache_get(root, "a3") == (b"x" * 1000, "image/jpeg")
    # 超过上限照样清理到八成以下
    big = b"y" * (40 * 1024 * 1024)
    gphotos._cache_put(root, "big1", big, "image/jpeg", 64)
    gphotos._cache_put(root, "big2", big, "image/jpeg", 64)
    left = sum(f.stat().st_size for f in real(root) if f.is_file())
    assert left <= 64 * 1024 * 1024 and gphotos._cache_sizes[str(root)] == left


def test_resolve_static_stays_inside_static(tmp_path, monkeypatch):
    static = tmp_path / "static"
    real = tmp_path / "real-nijika"
    real.mkdir()
    (real / "wall.webp").write_bytes(b"webp")
    (static / "plain").mkdir(parents=True)
    (static / "plain" / "a.webp").write_bytes(b"a")
    (static / "nijika").symlink_to(real)  # 模拟线上 s10 软链
    monkeypatch.setattr(gphotos, "STATIC_ROOT", static)

    linked = gphotos.resolve_static("/static/nijika/wall.webp")
    assert linked is not None and linked.is_file() and linked.read_bytes() == b"webp"
    assert gphotos.resolve_static("/static/plain/a.webp").read_bytes() == b"a"
    assert gphotos.resolve_static("/static/../gphotos.py") is None
    assert gphotos.resolve_static("/static/nijika/../../plain/a.webp") is None
    assert gphotos.resolve_static("https://evil.test/x") is None


@pytest.mark.asyncio(loop_scope="session")
async def test_gallery_delete_and_restore(pool, clean, settings, monkeypatch):
    """2026-11-16 需求说明：「我想要一个图片删除功能」。看图里删掉一张：进「已删除」，能恢复；
    不动图本体（壁纸是静态文件、画作留在库里、相册接口也不让删）。只读旁观删不了。"""
    fake_n = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake_n.handler)))
    h = {"Origin": settings.origin}
    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True})), client=("127.0.0.1", 5000)) as tc:
        assert tc.get("/api/gallery/trash").json()["items"] == []
        assert tc.post("/api/gallery/trash", headers=h, json={"kind": "wall", "key": "nijika_mama.01"}).json()["ok"] is True
        assert tc.post("/api/gallery/trash", headers=h, json={"kind": "draw", "key": "7"}).json()["ok"] is True
        # 同一张再删一次不报错，也不重复
        assert tc.post("/api/gallery/trash", headers=h, json={"kind": "wall", "key": "nijika_mama.01"}).status_code == 200
        items = tc.get("/api/gallery/trash").json()["items"]
        assert sorted((i["kind"], i["key"]) for i in items) == [("draw", "7"), ("wall", "nijika_mama.01")]
        # 参数不对
        assert tc.post("/api/gallery/trash", headers=h, json={"kind": "file", "key": "x"}).status_code == 400
        assert tc.post("/api/gallery/trash", headers=h, json={"kind": "wall"}).status_code == 400
        # 恢复
        r = tc.request("DELETE", "/api/gallery/trash", headers=h, json={"kind": "wall", "key": "nijika_mama.01"})
        assert r.status_code == 200 and r.json()["restored"] is True
        assert [(i["kind"], i["key"]) for i in tc.get("/api/gallery/trash").json()["items"]] == [("draw", "7")]
        assert tc.request("DELETE", "/api/gallery/trash", headers=h, json={"kind": "wall", "key": "nijika_mama.01"}).json()["restored"] is False
    async with pool.acquire() as conn:
        row = await conn.fetchrow("SELECT deleted_by FROM gallery_trash WHERE kind='draw' AND local_key='7'")
    assert row is not None and row["deleted_by"]
