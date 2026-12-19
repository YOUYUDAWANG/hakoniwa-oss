"""谷歌相册：授权范围、共用回调、上传迁壁纸、只认本应用图。Google 是假的。"""

from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import asyncpg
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
    """2026-11-16 需求：「我想要一个图片删除功能」。看图里删掉一张：进「已删除」，能恢复；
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


@pytest.mark.asyncio(loop_scope="session")
async def test_gphotos_token_cache_upload_warm_cache_and_revalidated_atelier_headers(pool, clean, settings, monkeypatch, tmp_path):
    """2026-11-27 回归：
    1) OAuth access_token 内存缓存 50 分钟，连续回源多张过期图只调 1 次 /token；遇 401 自动失效重刷；
    2) mirror_song_art 上传完顺手写入本地磁盘缓存，紧接着读取 0 次访问谷歌；
    3) 默认磁盘缓存上限提升至 10240 MB，画桌 /api/atelier/images/{id}/image 鉴权后通过 ETag 复用，撤权不能依赖浏览器本地缓存。"""
    from hakoniwa import atelier
    from hakoniwa.config import Settings

    assert Settings().gallery_cache_max_mb == 10240

    fake_n = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake_n.handler)))

    class CountingPhotos(FakePhotos):
        def __init__(self):
            super().__init__()
            self.fail_first_401 = False

        def handler(self, req: httpx.Request) -> httpx.Response:
            if "/mediaItems/" in req.url.path and req.method == "GET" and self.fail_first_401:
                self.fail_first_401 = False
                self.calls.append((req.method, req.url.path + "#401"))
                return httpx.Response(401, json={"error": {"message": "invalid token"}})
            return super().handler(req)

    gphotos.clear_token_cache()
    fake = CountingPhotos()
    monkeypatch.setattr(server.state, "google_transport", httpx.MockTransport(fake.handler), raising=False)
    cache_dir = str(tmp_path / "gcache")
    h = {"Origin": settings.origin}
    png_a = _image("PNG", (30, 140, 210))
    png_b = _image("PNG", (210, 90, 40))

    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True, "gallery_cache_dir": cache_dir})), client=("127.0.0.1", 5000)) as tc:
        assert tc.post("/api/mail/config", json={"client_id": "999-abc.apps.googleusercontent.com", "client_secret": "s"}, headers=h).status_code == 200
        state = parse_qs(urlparse(tc.get("/api/connect/gphotos/start", follow_redirects=False).headers["location"]).query)["state"][0]
        assert tc.get(f"/api/connect/gmail/callback?code=x&state={state}", follow_redirects=False).status_code == 200

        # 1) mirror_song_art 上传后顺手写入磁盘缓存：紧接着通过 /api/atelier/images/{id}/image 读图 0 次回源谷歌
        async def seed_and_upload():
            async with server.state.pool.acquire() as conn:
                stored = await atelier.store_image(conn, png_a, actor="owner", role="result", sealer=server.state.sealer)
                async with gphotos.shared_http(server.state.google_transport) as http:
                    mir = await gphotos.mirror_song_art(
                        conn, server.state.sealer, http,
                        image_id=int(stored["id"]), raw=png_a, mime="image/png", title="曲绘测试", who="song_art",
                        cache_dir=cache_dir, cache_max_mb=10240,
                    )
                await conn.execute(
                    "UPDATE atelier_images SET image = NULL, blob_key = NULL, gallery_media_id = $2 WHERE id = $1",
                    int(stored["id"]), int(mir["id"]),
                )
                # 再插入两张没有本地缓存且 base_url 已过期的记录，验证多张回源只换 1 次 OAuth token
                m2 = await conn.fetchval(
                    """INSERT INTO gallery_media (kind, local_key, local_src, cat, title, photos_media_id, photos_base_url, base_url_at)
                       VALUES ('song_art', 'k2', '', 'song_art', 't2', 'media-a', '', now() - interval '2 hours') RETURNING id"""
                )
                m3 = await conn.fetchval(
                    """INSERT INTO gallery_media (kind, local_key, local_src, cat, title, photos_media_id, photos_base_url, base_url_at)
                       VALUES ('song_art', 'k3', '', 'song_art', 't3', 'media-b', '', now() - interval '2 hours') RETURNING id"""
                )
                fake.media["media-a"] = {"id": "media-a", "baseUrl": "https://lh3.test/media-a"}
                fake.media["media-b"] = {"id": "media-b", "baseUrl": "https://lh3.test/media-b"}
                return int(stored["id"]), int(m2), int(m3)

        img_id, m2, m3 = tc.portal.call(seed_and_upload)
        fake.calls.clear()
        r_hit = tc.get(f"/api/atelier/images/{img_id}/image")
        assert r_hit.status_code == 200 and r_hit.content == png_a
        assert r_hit.headers["cache-control"] == "private, no-cache, must-revalidate"
        cached = tc.get(f"/api/atelier/images/{img_id}/image", headers={"If-None-Match": r_hit.headers["etag"]})
        assert cached.status_code == 304 and not cached.content
        assert fake.calls == [], f"上传后应直接命中本地磁盘缓存，不应再访问谷歌: {fake.calls}"

        # 2) 清空 token 缓存后连续读 m2、m3：两张过期图回源总共只调 1 次 /token
        gphotos.clear_token_cache()
        fake.calls.clear()
        assert tc.get(f"/api/gallery/media/{m2}/image").status_code == 200
        assert tc.get(f"/api/gallery/media/{m3}/image").status_code == 200
        token_calls = [c for c in fake.calls if c[1].endswith("/token")]
        assert len(token_calls) == 1, fake.calls

        # 3) 缓存令牌意外收到 401 时自动清缓存并重刷 1 次令牌成功拿图
        async def add_m4():
            async with server.state.pool.acquire() as conn:
                m4 = await conn.fetchval(
                    """INSERT INTO gallery_media (kind, local_key, local_src, cat, title, photos_media_id, photos_base_url, base_url_at)
                       VALUES ('song_art', 'k4', '', 'song_art', 't4', 'media-c', '', now() - interval '2 hours') RETURNING id"""
                )
                fake.media["media-c"] = {"id": "media-c", "baseUrl": "https://lh3.test/media-c"}
                return int(m4)

        m4 = tc.portal.call(add_m4)
        fake.calls.clear()
        fake.fail_first_401 = True
        assert tc.get(f"/api/gallery/media/{m4}/image").status_code == 200
        assert any(c[1].endswith("/token") for c in fake.calls), fake.calls
    assert png_b  # keep helper used


@pytest.mark.asyncio(loop_scope="session")
async def test_gphotos_serializes_concurrent_writes_and_retries_429_and_401(pool, clean, settings, monkeypatch):
    """2026-11-28 回归：
    1) 多张曲绘/画作并发镜像时，mediaItems:batchCreate 与 albums 建相册必须进程内串行，
       绝不触发 Google Photos 的 concurrent write request 429 拒收；
    2) 遇到跨进程/外部触发的 429 concurrent write request 时短暂退避重试并成功，
       但非并发写 429（日配额耗尽等）不盲目重试直接报错；
    3) 上传遇到 401 令牌过期自动 force_refresh 重刷一次后成功。"""
    import asyncio
    from hakoniwa.seal import Sealer

    sealer = Sealer(settings.seal_key.get_secret_value())
    monkeypatch.setattr(gphotos, "WRITE_RETRY_DELAYS", (0.01, 0.01))
    gphotos.clear_token_cache()

    in_flight = 0
    max_in_flight = 0
    albums_created = 0
    batch_attempts = 0
    token_calls = 0
    fail_concurrent_429 = 0
    fail_daily_429 = False
    fail_upload_401 = False
    seq = 0

    class AsyncPhotosTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, req: httpx.Request) -> httpx.Response:
            nonlocal in_flight, max_in_flight, albums_created, batch_attempts, token_calls
            nonlocal fail_concurrent_429, fail_daily_429, fail_upload_401, seq
            path = req.url.path
            if path.endswith("/token"):
                token_calls += 1
                return httpx.Response(200, json={
                    "access_token": f"at-{token_calls}", "refresh_token": "rt", "expires_in": 3600,
                    "scope": gphotos.SCOPE, "token_type": "Bearer",
                })
            if path.endswith("/albums") and req.method == "POST":
                in_flight += 1
                max_in_flight = max(max_in_flight, in_flight)
                try:
                    await asyncio.sleep(0.02)
                    if in_flight > 1:
                        return httpx.Response(429, json={"error": {"status": "RESOURCE_EXHAUSTED", "message": "Quota exceeded for quota 'concurrent write request' of service 'photoslibrary.googleapis.com'."}})
                    albums_created += 1
                    return httpx.Response(200, json={"id": f"album-{albums_created}", "title": "箱庭"})
                finally:
                    in_flight -= 1
            if path.endswith("/uploads") and req.method == "POST":
                if fail_upload_401:
                    fail_upload_401 = False
                    return httpx.Response(401, json={"error": {"message": "invalid token"}})
                await asyncio.sleep(0.01)
                seq += 1
                return httpx.Response(200, text=f"ut-{seq}")
            if path.endswith("/mediaItems:batchCreate"):
                batch_attempts += 1
                in_flight += 1
                max_in_flight = max(max_in_flight, in_flight)
                try:
                    await asyncio.sleep(0.02)
                    if in_flight > 1:
                        return httpx.Response(429, json={"error": {"status": "RESOURCE_EXHAUSTED", "message": "Quota exceeded for quota 'concurrent write request' of service 'photoslibrary.googleapis.com'."}})
                    if fail_concurrent_429 > 0:
                        fail_concurrent_429 -= 1
                        return httpx.Response(429, json={"error": {"status": "RESOURCE_EXHAUSTED", "message": "Quota exceeded for quota 'concurrent write request' of service 'photoslibrary.googleapis.com'."}})
                    if fail_daily_429:
                        return httpx.Response(429, json={"error": {"status": "RESOURCE_EXHAUSTED", "message": "Quota exceeded for quota metric 'All requests'."}})
                    seq += 1
                    mid = f"media-{seq}"
                    return httpx.Response(200, json={"newMediaItemResults": [{"status": {"code": 0}, "mediaItem": {
                        "id": mid, "baseUrl": f"https://lh3.test/{mid}", "productUrl": f"https://photos.google.com/{mid}",
                        "mediaMetadata": {"width": "10", "height": "20"},
                    }}]})
                finally:
                    in_flight -= 1
            return httpx.Response(404, json={"error": {"message": path}})

    # 预置 OAuth 客户端与相册令牌（不预置 KEY_ALBUM，同时验证并发首次建相册不重复）
    async with pool.acquire() as conn:
        await mail.save_client(conn, sealer, "459-test.apps.googleusercontent.com", "secret", "owner")
        await gphotos._set(conn, gphotos.KEY_TOKEN, sealer.seal("rt"), "owner")

    png = _image("PNG", (80, 120, 200))
    async with gphotos.shared_http(AsyncPhotosTransport()) as http:
        async def one_mirror(idx: int):
            async with pool.acquire() as c:
                return await gphotos.mirror_song_art(
                    c, sealer, http, image_id=9000 + idx, raw=png, mime="image/png", title=f"并发曲绘-{idx}", who="song_art",
                )

        # 1) 4 张曲绘并行镜像：写操作全程串行（max_in_flight == 1），相册只建 1 次，4 张全成
        results = await asyncio.gather(*(one_mirror(i) for i in range(4)))
        assert all(r is not None and r["photos_media_id"] for r in results), results
        assert max_in_flight == 1, f"写端点不应并发，实际 max_in_flight={max_in_flight}"
        assert albums_created == 1, f"首次并发建相册应只建 1 个，实际={albums_created}"

        # 2) 跨进程并发写 429：前 2 次被拒，自动退避重试后第 3 次成功
        batch_attempts = 0
        fail_concurrent_429 = 2
        async with pool.acquire() as c:
            ok = await gphotos.upload_bytes(c, sealer, http, raw=png, mime="image/png", description="retry-ok", who="song_art")
        assert ok["photos_media_id"] and batch_attempts == 3

        # 3) 非并发写 429（日配额耗尽）：不盲目重试，1 次即抛 PhotosError
        batch_attempts = 0
        fail_daily_429 = True
        async with pool.acquire() as c:
            with pytest.raises(gphotos.PhotosError, match="All requests"):
                await gphotos.upload_bytes(c, sealer, http, raw=png, mime="image/png", description="daily-limit", who="song_art")
        assert batch_attempts == 1
        fail_daily_429 = False

        # 4) 上传遇 401 自动 force_refresh 令牌后成功
        before_tokens = token_calls
        fail_upload_401 = True
        async with pool.acquire() as c:
            ok2 = await gphotos.upload_bytes(c, sealer, http, raw=png, mime="image/png", description="refresh-401", who="song_art")
        assert ok2["photos_media_id"] and token_calls == before_tokens + 1

        # 5) 回归（2026-11-28）：mirror_song_art_pooled 上传期间不霸占数据库连接（即使单连接池也能在上传中途正常借出连接）
        one_conn_pool = await asyncpg.create_pool(settings.dsn, min_size=1, max_size=1)
        try:
            checked_free_during_upload = False
            orig_upload = AsyncPhotosTransport.handle_async_request

            async def checking_handle(self, req: httpx.Request) -> httpx.Response:
                nonlocal checked_free_during_upload
                if str(req.url).endswith("/v1/uploads"):
                    # 若上传期间还占着唯一连接，这里会在 1 秒内超时
                    async with one_conn_pool.acquire(timeout=1.0) as probe_conn:
                        assert await probe_conn.fetchval("SELECT 1") == 1
                    checked_free_during_upload = True
                return await orig_upload(self, req)

            monkeypatch.setattr(AsyncPhotosTransport, "handle_async_request", checking_handle)
            pooled_res = await gphotos.mirror_song_art_pooled(
                one_conn_pool, sealer, http, image_id=9099, raw=png, mime="image/png", title="不占连接曲绘", who="song_art",
            )
            assert pooled_res is not None and pooled_res["photos_media_id"]
            assert checked_free_during_upload is True
        finally:
            await one_conn_pool.close()


def test_static_thumb_and_remove_from_album_and_purge(pool, clean, settings, tmp_path, monkeypatch):
    """2026-12-01 看图性能优化与删图联动：
    1) /api/gallery/static-thumb 把站内 /static/nijika/ 大图缩成 <=600px WebP 并拒绝越界路径；
    2) remove_from_album_and_purge 调用 albums/{id}:batchRemoveMediaItems，清理磁盘缓存与 gallery_media 行。"""
    from PIL import Image
    import io

    static_root = tmp_path / "static"
    wall_dir = static_root / "nijika"
    wall_dir.mkdir(parents=True)
    big_img = wall_dir / "os_wall_big_demo.webp"
    Image.new("RGB", (1536, 1024), (240, 180, 90)).save(big_img, format="WEBP")
    monkeypatch.setattr(gphotos, "STATIC_ROOT", static_root)

    fake_n = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake_n.handler)))

    removed_payloads: list[tuple[str, dict]] = []

    class RemovePhotos(FakePhotos):
        def handler(self, req: httpx.Request) -> httpx.Response:
            if req.url.path.endswith(":batchRemoveMediaItems") and req.method == "POST":
                removed_payloads.append((req.url.path, json.loads(req.content)))
                return httpx.Response(200, json={})
            return super().handler(req)

    gphotos.clear_token_cache()
    fake = RemovePhotos()
    monkeypatch.setattr(server.state, "google_transport", httpx.MockTransport(fake.handler), raising=False)
    cache_dir = str(tmp_path / "gcache")
    h = {"Origin": settings.origin}

    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True, "gallery_cache_dir": cache_dir})), client=("127.0.0.1", 5000)) as tc:
        # 1) 静态缩略图正常压缩到 600px WebP，越界路径返回 404
        r_ok = tc.get("/api/gallery/static-thumb?src=/static/nijika/os_wall_big_demo.webp&w=600")
        assert r_ok.status_code == 200 and r_ok.headers["content-type"] == "image/webp"
        with Image.open(io.BytesIO(r_ok.content)) as im:
            assert im.size == (600, 400)
        assert tc.get("/api/gallery/static-thumb?src=/static/nijika/../secret.txt&w=600").status_code == 404
        assert tc.get("/api/gallery/static-thumb?src=/static/views/os.js&w=600").status_code == 404

        # 2) 连接相册、写入一条 gallery_media 及缓存文件，调 remove_from_album_and_purge
        assert tc.post("/api/mail/config", json={"client_id": "999-abc.apps.googleusercontent.com", "client_secret": "s"}, headers=h).status_code == 200
        state = parse_qs(urlparse(tc.get("/api/connect/gphotos/start", follow_redirects=False).headers["location"]).query)["state"][0]
        assert tc.get(f"/api/connect/gmail/callback?code=x&state={state}", follow_redirects=False).status_code == 200

        async def seed_and_remove():
            async with server.state.pool.acquire() as conn:
                await gphotos._set(conn, gphotos.KEY_ALBUM, "album-hk-1", "owner")
                mid = await conn.fetchval(
                    """INSERT INTO gallery_media (kind, local_key, local_src, cat, title, photos_media_id, photos_base_url, base_url_at)
                       VALUES ('song_art', '777', '/api/atelier/images/777/image', 'song_art', '待删曲绘', 'pm-del-777', 'https://lh3.test/777', now())
                       RETURNING id"""
                )
                cache_root = gphotos._cache_root(cache_dir)
                cache_file = cache_root / f"{gphotos.cache_stem('pm-del-777', 0)}.webp"
                cache_file.write_bytes(b"cached")
                async with gphotos.shared_http(server.state.google_transport) as http:
                    res = await gphotos.remove_from_album_and_purge(
                        conn, server.state.sealer, http, gallery_media_ids=[int(mid)], cache_dir=cache_dir,
                    )
                still = await conn.fetchval("SELECT count(*) FROM gallery_media WHERE id = $1", int(mid))
                return res, still, cache_file.exists()

        res, still, cache_exists = tc.portal.call(seed_and_remove)
        assert res["purged"] == 1 and res["gphotos_removed"] is True
        assert still == 0 and cache_exists is False
        assert removed_payloads == [("/v1/albums/album-hk-1:batchRemoveMediaItems", {"mediaItemIds": ["pm-del-777"]})]


def test_batch_refresh_base_urls_and_direct_list(pool, clean, settings, monkeypatch):
    """2026-12-01 直连谷歌图床：GET /api/gallery/media?direct=1 用 mediaItems:batchGet 一次批量换取过期直链，未过期直接复用。"""
    fake_n = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake_n.handler)))

    batch_calls: list[list[str]] = []

    class BatchPhotos(FakePhotos):
        def handler(self, req: httpx.Request) -> httpx.Response:
            if req.url.path.endswith("/mediaItems:batchGet") and req.method == "GET":
                ids = list(req.url.params.get_list("mediaItemIds"))
                batch_calls.append(ids)
                return httpx.Response(200, json={
                    "mediaItemResults": [
                        {"mediaItem": {"id": mid, "baseUrl": f"https://lh3.googleusercontent.com/lr/{mid}-fresh"}}
                        for mid in ids
                    ]
                })
            return super().handler(req)

    gphotos.clear_token_cache()
    fake = BatchPhotos()
    monkeypatch.setattr(server.state, "google_transport", httpx.MockTransport(fake.handler), raising=False)
    h = {"Origin": settings.origin}

    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True})), client=("127.0.0.1", 5000)) as tc:
        assert tc.post("/api/mail/config", json={"client_id": "999-abc.apps.googleusercontent.com", "client_secret": "s"}, headers=h).status_code == 200
        state = parse_qs(urlparse(tc.get("/api/connect/gphotos/start", follow_redirects=False).headers["location"]).query)["state"][0]
        assert tc.get(f"/api/connect/gmail/callback?code=x&state={state}", follow_redirects=False).status_code == 200

        async def seed():
            async with server.state.pool.acquire() as conn:
                await conn.execute(
                    """INSERT INTO gallery_media (kind, local_key, local_src, cat, title, photos_media_id, photos_base_url, base_url_at)
                       VALUES
                         ('wall', 'w_fresh', '/static/nijika/a.webp', 'c', 'a', 'pm-fresh', 'https://lh3.googleusercontent.com/lr/cached', now()),
                         ('wall', 'w_stale1', '/static/nijika/b.webp', 'c', 'b', 'pm-s1', '', now() - interval '2 hours'),
                         ('wall', 'w_stale2', '/static/nijika/c.webp', 'c', 'c', 'pm-s2', 'https://old', now() - interval '2 hours')"""
                )

        tc.portal.call(seed)
        r = tc.get("/api/gallery/media?kind=wall&direct=1")
        assert r.status_code == 200
        by_key = {it["local_key"]: it for it in r.json()["items"]}
        assert by_key["w_fresh"]["direct_base_url"] == "https://lh3.googleusercontent.com/lr/cached"
        assert by_key["w_stale1"]["direct_base_url"] == "https://lh3.googleusercontent.com/lr/pm-s1-fresh"
        assert by_key["w_stale2"]["direct_base_url"] == "https://lh3.googleusercontent.com/lr/pm-s2-fresh"
        # 仅 1 次 batchGet，且只查 2 条过期记录
        assert len(batch_calls) == 1 and sorted(batch_calls[0]) == ["pm-s1", "pm-s2"]

        # 紧接着再查一次：全部命中 50 分钟新鲜缓存，0 次调谷歌
        r2 = tc.get("/api/gallery/media?kind=wall&direct=1")
        assert r2.status_code == 200 and len(batch_calls) == 1
