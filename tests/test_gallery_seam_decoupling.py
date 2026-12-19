"""Step 5.4 PR 1 永久 AST 守门与解耦行为测试（Gallery 拆仓前置防回潮）。

锁死以下接缝边界：
1. `gphotos.py` 与 `gallery_sources.py` 绝不再横向导入 `mail*`；
2. `mail.py` 与 `mail_http.py` 绝不再直接导入 `gphotos*` 或 `gallery_sources*`；
3. `google_oauth.py` 绝不反向导入 `mail*`、`gphotos*` 或 `gallery_sources*`；
4. `nijika_drawings.py` 绝不再包含对 `gallery_trash` 的裸 SQL；
5. `/api/connect/gphotos/start` 归属 `gphotos.build_routes()`，且 `/api/connect/gmail/callback` 经 `google_oauth` 回调注册表动态派发；
6. `mail.MailError` / `mail.ReauthError` 等既有符号保持 100% 向后兼容；`gphotos.clear_trash_entry` 行为正确。
"""

from __future__ import annotations

import ast
from contextlib import asynccontextmanager
from pathlib import Path
import re
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / "hakoniwa"

_SQL_RX = re.compile(r"\b(?:SELECT|FROM|INSERT|UPDATE|DELETE|JOIN|TO_REGCLASS)\b", re.I)


def _imported_internal_modules(py_path: Path) -> set[str]:
    tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=str(py_path))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                name = alias.name
                if name.startswith("hakoniwa."):
                    found.add(name.removeprefix("hakoniwa.").split(".")[0])
                else:
                    found.add(name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if node.level > 0:
                if mod:
                    found.add(mod.split(".")[0])
                else:
                    for alias in node.names:
                        found.add(alias.name.split(".")[0])
            elif mod.startswith("hakoniwa."):
                found.add(mod.removeprefix("hakoniwa.").split(".")[0])
            elif mod == "hakoniwa":
                for alias in node.names:
                    found.add(alias.name.split(".")[0])
    return found


def _raw_sql_hits(py_path: Path, tokens: tuple[str, ...]) -> list[str]:
    src = py_path.read_text(encoding="utf-8")
    tree = ast.parse(src, filename=str(py_path))
    return [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and _SQL_RX.search(node.value)
        and any(tok in node.value for tok in tokens)
    ]


def test_gphotos_and_gallery_sources_do_not_import_mail():
    for rel in ("gphotos.py", "gallery_sources.py"):
        mods = _imported_internal_modules(PKG / rel)
        bad = sorted(m for m in mods if m == "mail" or m.startswith("mail_"))
        assert not bad, f"hakoniwa/{rel} 不允许横向导入 Mail 模块：{bad}"
    assert "google_oauth" in _imported_internal_modules(PKG / "gphotos.py")


def test_mail_and_mail_http_do_not_import_gphotos_or_gallery_sources():
    for rel in ("mail.py", "mail_http.py"):
        mods = _imported_internal_modules(PKG / rel)
        bad = sorted(
            m for m in mods
            if m == "gphotos" or m.startswith("gphotos_") or m == "gallery_sources" or m.startswith("gallery_")
        )
        assert not bad, f"hakoniwa/{rel} 不允许导入 Gallery/GPhotos 模块：{bad}"
    assert "google_oauth" in _imported_internal_modules(PKG / "mail.py")
    assert "google_oauth" in _imported_internal_modules(PKG / "mail_http.py")


def test_google_oauth_has_no_mail_or_gallery_imports():
    mods = _imported_internal_modules(PKG / "google_oauth.py")
    bad = sorted(
        m for m in mods
        if m in ("mail", "gphotos", "gallery_sources", "http_core", "server")
        or m.startswith(("mail_", "gphotos_", "gallery_"))
    )
    assert not bad, f"hakoniwa/google_oauth.py 必须零业务域/路由层导入：{bad}"


def test_nijika_drawings_contains_no_raw_gallery_trash_sql():
    hits = _raw_sql_hits(PKG / "nijika_drawings.py", ("gallery_trash",))
    assert not hits, f"hakoniwa/nijika_drawings.py 不允许手写 gallery_trash 裸 SQL：{hits}"


def test_mail_error_and_oauth_primitives_backward_compatible():
    from hakoniwa import google_oauth, mail

    assert mail.MailError is google_oauth.GoogleOAuthError
    assert mail.ReauthError is google_oauth.GoogleReauthError
    assert issubclass(mail.ReauthError, mail.MailError)
    assert mail.Client is google_oauth.Client
    assert mail.AUTH_URL == google_oauth.AUTH_URL
    assert mail.TOKEN_URL == google_oauth.TOKEN_URL
    assert mail.REVOKE_URL == google_oauth.REVOKE_URL
    assert mail.redirect_uri is google_oauth.redirect_uri
    assert mail.load_client is google_oauth.load_client
    assert mail.save_client is google_oauth.save_client
    assert mail.access_token is google_oauth.access_token
    assert mail._post_token is google_oauth.post_token  # noqa: SLF001


def test_gphotos_start_route_owned_by_gphotos_not_mail_http():
    from hakoniwa import config, gphotos, mail_http, seal, server

    mail_paths = {getattr(r, "path", "") for r in mail_http.routes()}
    assert "/api/connect/gphotos/start" not in mail_paths

    valid_key = seal.new_key()
    s = config.Settings(
        _env_file=None,
        database_url="postgresql://x:x@127.0.0.1:5432/x",
        seal_key=valid_key,
    )
    app = server.build_app(s)
    app_paths = {getattr(r, "path", "") for r in app.routes}
    assert "/api/connect/gphotos/start" in app_paths
    assert "/api/connect/gphotos" in app_paths
    assert google_oauth_handler_registered(gphotos.PROVIDER)


def google_oauth_handler_registered(provider: str) -> bool:
    from hakoniwa import google_oauth

    return google_oauth.get_callback_handler(provider) is not None


@pytest.mark.asyncio(loop_scope="session")
async def test_google_oauth_callback_dynamic_dispatch_and_clear_trash_entry(pool, clean, settings):
    """验证 google_oauth 动态回调派发（成功、ApiDisabled 清理设置、卸载不命中）与 clear_trash_entry。"""
    from hakoniwa import google_oauth, gphotos
    from hakoniwa.auth import Principal
    from hakoniwa.seal import Sealer

    sealer = Sealer(settings.seal_key.get_secret_value())
    who = Principal(kind="owner", name="dev", scopes=frozenset({"read", "write", "sealed"}))
    audits: list[tuple[str, bool]] = []

    async def fake_audit(_who: Any, action: str, _params: Any, _res: Any, *, ok: bool = True) -> None:
        audits.append((action, ok))

    def _make_http(api_enabled: bool):
        def handler(req: httpx.Request) -> httpx.Response:
            p = req.url.path
            if p.endswith("/token"):
                return httpx.Response(
                    200,
                    json={
                        "access_token": "at-1",
                        "refresh_token": "rt-1",
                        "expires_in": 3600,
                        "scope": gphotos.SCOPE,
                        "token_type": "Bearer",
                    },
                )
            if p.endswith("/albums") and req.method == "POST":
                if not api_enabled:
                    return httpx.Response(
                        403,
                        json={
                            "error": {
                                "status": "PERMISSION_DENIED",
                                "message": "Google Photos Library API has not been used in project before or it is disabled.",
                            }
                        },
                    )
                return httpx.Response(200, json={"id": "album-pr1", "title": "箱庭"})
            return httpx.Response(404, json={"error": {"message": p}})

        @asynccontextmanager
        async def _ctx():
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as cli:
                yield cli

        return _ctx

    st = SimpleNamespace(pool=pool, sealer=sealer, settings=settings)

    async with pool.acquire() as conn:
        await google_oauth.save_client(conn, sealer, "123456-pr1.apps.googleusercontent.com", "sec-pr1", "owner")

        # 1) 成功动态派发
        url = await gphotos.start(conn, sealer, settings, "owner")
        state_ok = parse_qs(urlparse(url).query)["state"][0]
        matched = await google_oauth.match_callback_handler(conn, state_ok)
        assert matched is not None and matched.provider == gphotos.PROVIDER

    resp_ok = await matched.handle_callback_fn(
        {"code": "code-1", "state": state_ok},
        who,
        state=st,
        google_http=_make_http(api_enabled=True),
        audit_fn=fake_audit,
    )
    assert resp_ok.status_code == 200 and "谷歌相册连上了" in resp_ok.body.decode("utf-8")
    assert ("gphotos_connect", True) in audits
    async with pool.acquire() as conn:
        assert (await gphotos.status(conn))["connected"] is True

    # 2) ApiDisabled 时 gphotos 回调自身清理 settings['gphotos.*']（不依赖 mail_http）
    async with pool.acquire() as conn:
        await conn.execute("DELETE FROM settings WHERE key = $1", gphotos.KEY_ALBUM)
        url2 = await gphotos.start(conn, sealer, settings, "owner")
        state_dis = parse_qs(urlparse(url2).query)["state"][0]
        matched2 = await google_oauth.match_callback_handler(conn, state_dis)
        assert matched2 is not None

    resp_dis = await matched2.handle_callback_fn(
        {"code": "code-2", "state": state_dis},
        who,
        state=st,
        google_http=_make_http(api_enabled=False),
        audit_fn=fake_audit,
    )
    assert resp_dis.status_code == 200 and "还没启用 Google Photos Library API" in resp_dis.body.decode("utf-8")
    assert ("gphotos_connect", False) in audits
    async with pool.acquire() as conn:
        assert (await gphotos.status(conn))["connected"] is False

    # 3) 卸载回调注册后不再命中（独立拆仓解耦态）
    async with pool.acquire() as conn:
        url3 = await gphotos.start(conn, sealer, settings, "owner")
        state_unreg = parse_qs(urlparse(url3).query)["state"][0]
        gphotos.unregister_oauth_callback()
        try:
            assert await google_oauth.match_callback_handler(conn, state_unreg) is None
        finally:
            gphotos.register_oauth_callback()

    # 4) clear_trash_entry 正常清理且幂等
    async with pool.acquire() as conn:
        await gphotos.trash_item(conn, kind="draw", key="77", who="owner")
        assert await gphotos.clear_trash_entry(conn, kind="draw", local_key="77") is True
        assert await gphotos.clear_trash_entry(conn, kind="draw", local_key="77") is False
        assert await gphotos.list_trash(conn) == []


# ---------- Step 5.4 PR 2：实时媒体双模适配器 + 独立 gallery_app ASGI 守门与端到端测试 ----------


def test_atelier_song_art_and_drawings_only_depend_on_gallery_runtime_adapter():
    """PR 2 永久 AST 守门：atelier / music_song_art* / nijika_drawings 零直接导入 gphotos/gallery_sources，且 atelier 零 gallery_media 表 SQL。"""
    for rel in ("atelier.py", "music_song_art.py", "music_song_art_v2.py", "nijika_drawings.py"):
        mods = _imported_internal_modules(PKG / rel)
        bad = sorted(
            m for m in mods
            if m != "gallery_runtime_adapter"
            and (m == "gphotos" or m.startswith("gphotos_") or m == "gallery_sources" or m.startswith("gallery_"))
        )
        assert not bad, f"hakoniwa/{rel} 不允许直接导入 Gallery/GPhotos 模块，请改走 gallery_runtime_adapter：{bad}"
        assert "gallery_runtime_adapter" in mods, f"hakoniwa/{rel} 必须经 gallery_runtime_adapter 访问 Gallery 能力"

    gm_table_rx = re.compile(r"\b(?:FROM|JOIN|INTO|UPDATE|DELETE\s+FROM)\s+(?:gallery_media|gallery_trash|gallery_sources)\b", re.I)
    atelier_tree = ast.parse((PKG / "atelier.py").read_text(encoding="utf-8"), filename="atelier.py")
    atelier_gm_sql = [
        node.value
        for node in ast.walk(atelier_tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and gm_table_rx.search(node.value)
    ]
    assert not atelier_gm_sql, f"hakoniwa/atelier.py 不允许保留对 Gallery 表的裸 SQL：{atelier_gm_sql}"


def test_mount_gallery_in_core_toggle_controls_core_api_gallery_routes():
    """mount_gallery_in_core=True（默认）保持现网零变化；False 时核心彻底不挂载 /api/gallery/* 与 /api/connect/gphotos*，由独立 gallery_app 承接。"""
    from hakoniwa import config, gallery_app, seal, server

    valid_key = seal.new_key()
    s_default = config.Settings(
        _env_file=None,
        database_url="postgresql://x:x@127.0.0.1:5432/x",
        seal_key=valid_key,
    )
    assert s_default.mount_gallery_in_core is True
    core_default = server.build_app(s_default)
    default_paths = {getattr(r, "path", "") for r in core_default.routes}
    assert "/api/gallery/media" in default_paths
    assert "/api/gallery/feed" in default_paths
    assert "/api/connect/gphotos" in default_paths
    assert "/api/connect/gphotos/start" in default_paths

    s_detached = config.Settings(
        _env_file=None,
        database_url="postgresql://x:x@127.0.0.1:5432/x",
        seal_key=valid_key,
        mount_gallery_in_core=False,
    )
    core_detached = server.build_app(s_detached)
    detached_gallery_paths = sorted(
        p for r in core_detached.routes
        if (p := getattr(r, "path", "")).startswith("/api/gallery") or p.startswith("/api/connect/gphotos")
    )
    assert not detached_gallery_paths, f"mount_gallery_in_core=False 时核心不应挂载 Gallery 路由：{detached_gallery_paths}"

    standalone = gallery_app.create_gallery_app(s_detached, internal_token="tok-gallery-check")
    standalone_paths = {getattr(r, "path", "") for r in standalone.routes}
    assert "/health" in standalone_paths
    for internal_path in (
        "/internal/gallery/media/{media_id:int}/bytes",
        "/internal/gallery/media/refresh-urls",
        "/internal/gallery/mirror",
        "/internal/gallery/purge",
        "/internal/gallery/trash/clear",
    ):
        assert internal_path in standalone_paths
    for public_path in (
        "/api/connect/gphotos/start",
        "/api/connect/gphotos",
        "/api/gallery/trash",
        "/api/gallery/media",
        "/api/gallery/media/{media_id:int}/image",
        "/api/gallery/static-thumb",
        "/api/gallery/migrate",
        "/api/gallery/prefs",
        "/api/gallery/sources",
        "/api/gallery/sources/link",
        "/api/gallery/feed",
        "/api/gallery/author",
        "/api/gallery/fav",
        "/api/gallery/follow",
        "/api/gallery/px",
        "/api/gallery/ugoira/{illust_id:int}",
        "/api/gallery/ugoira/{illust_id:int}/meta",
    ):
        assert public_path in standalone_paths


@pytest.mark.asyncio
async def test_gallery_app_internal_endpoints_reject_missing_wrong_or_unconfigured_token():
    """内部端点强制常量时间校验 X-Hakoniwa-Internal-Token：未配置/缺失/错误一律拒止（401/403），绝不裸奔。"""
    from hakoniwa import config, gallery_app

    endpoints = (
        ("GET", "/internal/gallery/media/1/bytes", None),
        ("POST", "/internal/gallery/media/refresh-urls", {"media_ids": [1]}),
        ("POST", "/internal/gallery/mirror", {"kind": "drawing", "drawing_id": 1, "raw_b64": "QQ=="}),
        ("POST", "/internal/gallery/purge", {"gallery_media_ids": [1]}),
        ("POST", "/internal/gallery/trash/clear", {"kind": "draw", "local_key": "1"}),
    )

    s_no_tok = config.Settings(
        _env_file=None,
        database_url="postgresql://x:x@127.0.0.1:5432/x",
        gallery_internal_token="",
    )
    app_no_tok = gallery_app.create_gallery_app(s_no_tok)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app_no_tok), base_url="http://gallery.test") as cli:
        for method, path, payload in endpoints:
            r = await cli.request(method, path, json=payload)
            assert r.status_code == 403 and r.json()["error"] == "internal_token_not_configured"

    s_tok = config.Settings(
        _env_file=None,
        database_url="postgresql://x:x@127.0.0.1:5432/x",
        gallery_internal_token="secret-gallery-internal-token",
    )
    app_tok = gallery_app.create_gallery_app(s_tok)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app_tok), base_url="http://gallery.test") as cli:
        for method, path, payload in endpoints:
            r_missing = await cli.request(method, path, json=payload)
            assert r_missing.status_code == 401 and r_missing.json()["error"] == "internal_unauthorized"
            r_wrong = await cli.request(
                method,
                path,
                json=payload,
                headers={"X-Hakoniwa-Internal-Token": "wrong-token"},
            )
            assert r_wrong.status_code == 403 and r_wrong.json()["error"] == "internal_forbidden"


@pytest.mark.asyncio(loop_scope="session")
async def test_gallery_runtime_adapter_dual_mode_e2e_and_graceful_degradation(pool, clean, settings, tmp_path):
    """PR 2 双模端到端验收：
    ① 进程内默认模式与 ② create_gallery_app() 独立 ASGI HTTP 模式均支持 mirror / refresh-urls / bytes / trash/clear / purge；
    ③ 独立服务不可达时全部适配器方法平滑降级，绝不拖死画桌/曲绘/画画主链。
    """
    import json

    from hakoniwa import gallery_app, gallery_runtime_adapter, google_oauth, gphotos
    from hakoniwa.seal import Sealer
    from test_space_wallpaper import _image

    sample_png = _image("PNG", (12, 34, 56))
    sealer = Sealer(settings.seal_key.get_secret_value())
    gphotos.clear_token_cache()

    class _FakeGPhotosBackend:
        def __init__(self) -> None:
            self._n = 0
            self.media: dict[str, dict[str, Any]] = {}

        def handler(self, req: httpx.Request) -> httpx.Response:
            p = req.url.path
            if p.endswith("/token"):
                return httpx.Response(200, json={"access_token": "at-e2e", "expires_in": 3600, "token_type": "Bearer"})
            if p.endswith("/albums") and req.method == "POST":
                return httpx.Response(200, json={"id": "album-e2e", "title": "箱庭"})
            if p.endswith("/uploads") and req.method == "POST":
                self._n += 1
                return httpx.Response(200, text=f"up-tok-{self._n}")
            if p.endswith("/mediaItems:batchCreate"):
                self._n += 1
                mid = f"gmid-{self._n}"
                item = {
                    "id": mid,
                    "baseUrl": f"https://lh3.test/{mid}",
                    "productUrl": f"https://photos.google.com/{mid}",
                    "mediaMetadata": {"width": "32", "height": "32"},
                }
                self.media[mid] = item
                return httpx.Response(200, json={"newMediaItemResults": [{"status": {"code": 0}, "mediaItem": item}]})
            if p.endswith("/mediaItems:batchGet"):
                ids = req.url.params.get_list("mediaItemIds")
                return httpx.Response(
                    200,
                    json={"mediaItemResults": [{"mediaItem": self.media[m]} for m in ids if m in self.media]},
                )
            if ":batchRemoveMediaItems" in p and req.method == "POST":
                return httpx.Response(200, json={})
            if "/mediaItems/" in p and req.method == "GET":
                mid = p.rsplit("/", 1)[-1]
                if mid in self.media:
                    return httpx.Response(200, json=self.media[mid])
                return httpx.Response(404, json={"error": {"message": "not found"}})
            if "lh3.test" in str(req.url.host):
                return httpx.Response(200, content=sample_png, headers={"content-type": "image/png"})
            return httpx.Response(404, json={"error": {"message": p}})

    backend = _FakeGPhotosBackend()
    google_tr = httpx.MockTransport(backend.handler)

    async with pool.acquire() as conn:
        await google_oauth.save_client(conn, sealer, "123456-e2e.apps.googleusercontent.com", "sec-e2e", "owner")
        await conn.execute(
            """INSERT INTO settings(key, value, updated_by) VALUES
               ($1, $2, 'owner'), ($3, 'album-e2e', 'owner')
               ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value""",
            gphotos.KEY_TOKEN, sealer.seal("rt-e2e"), gphotos.KEY_ALBUM,
        )

    cache_dir = str(tmp_path / "gallery-cache")
    local_settings = settings.model_copy(
        update={
            "gallery_cache_dir": cache_dir,
            "gallery_internal_url": "",
            "gallery_internal_token": "",
        }
    )
    local_st = SimpleNamespace(pool=pool, sealer=sealer, settings=local_settings, google_transport=google_tr)

    # ① 进程内默认模式
    mir_sa = await gallery_runtime_adapter.mirror_song_art_pooled(
        local_st, image_id=101, raw=sample_png, mime="image/png", title="晴る", who="song_art",
    )
    assert mir_sa is not None and isinstance(mir_sa["id"], int)
    sa_mid = int(mir_sa["id"])

    async with pool.acquire() as conn:
        urls_inproc = await gallery_runtime_adapter.batch_refresh_media_urls(conn, [sa_mid], st=local_st)
        assert urls_inproc[sa_mid].startswith("https://lh3.test/")
        fetched_inproc = await gallery_runtime_adapter.fetch_media_bytes(conn, sa_mid, st=local_st)
        assert fetched_inproc == (sample_png, "image/png")

    # ② create_gallery_app() 独立 ASGI HTTP 模式
    tok = "e2e-gallery-internal-token"
    svc_settings = local_settings.model_copy(update={"gallery_internal_token": tok})
    standalone_app = gallery_app.create_gallery_app(
        svc_settings,
        pool=pool,
        sealer=sealer,
        google_transport=google_tr,
    )
    asgi_transport = httpx.ASGITransport(app=standalone_app)

    async with httpx.AsyncClient(transport=asgi_transport, base_url="http://gallery.internal") as cli:
        hr = await cli.get("/health")
        assert hr.status_code == 200 and hr.json()["ok"] is True and hr.json()["service"] == "hakoniwa-gallery"

    remote_settings = local_settings.model_copy(
        update={"gallery_internal_url": "http://gallery.internal", "gallery_internal_token": tok}
    )
    remote_st = SimpleNamespace(
        pool=pool,
        sealer=sealer,
        settings=remote_settings,
        gallery_internal_transport=asgi_transport,
    )

    mir_sa_http = await gallery_runtime_adapter.mirror_song_art_pooled(
        remote_st, image_id=202, raw=sample_png, mime="image/png", title="夜駆ける", who="song_art",
    )
    assert mir_sa_http is not None and isinstance(mir_sa_http["id"], int)
    sa_http_mid = int(mir_sa_http["id"])

    mir_dr_http = await gallery_runtime_adapter.mirror_drawing(
        None, remote_st, drawing_id=303, raw=sample_png, mime="image/png", title="虹夏速写", who="owner",
    )
    assert mir_dr_http is not None and isinstance(mir_dr_http["id"], int)
    dr_http_mid = int(mir_dr_http["id"])

    async with pool.acquire() as conn:
        # 清掉 base_url_at 迫使走 batchGet 刷新直链
        await conn.execute("UPDATE gallery_media SET base_url_at = NULL WHERE id = ANY($1::bigint[])", [sa_http_mid, dr_http_mid])
        urls_http = await gallery_runtime_adapter.batch_refresh_media_urls(conn, [sa_http_mid, dr_http_mid], st=remote_st)
        assert urls_http[sa_http_mid].startswith("https://lh3.test/")
        assert urls_http[dr_http_mid].startswith("https://lh3.test/")

        got_bytes = await gallery_runtime_adapter.fetch_media_bytes(conn, sa_http_mid, st=remote_st)
        assert got_bytes == (sample_png, "image/png")
        got_pool_bytes = await gallery_runtime_adapter.fetch_media_bytes_via_pool(dr_http_mid, st=remote_st)
        assert got_pool_bytes == (sample_png, "image/png")

        await gphotos.trash_item(conn, kind="draw", key="303", who="owner")
        assert await gallery_runtime_adapter.clear_trash_entry(conn, kind="draw", local_key="303", st=remote_st) is True
        assert await gallery_runtime_adapter.clear_trash_entry(conn, kind="draw", local_key="303", st=remote_st) is False

        purged = await gallery_runtime_adapter.purge_media(
            conn, remote_st, gallery_media_ids=[dr_http_mid], kind_keys=[("drawing", "303")],
        )
        assert purged["purged"] == 1 and purged["gphotos_removed"] is True
        assert await conn.fetchval("SELECT count(*) FROM gallery_media WHERE id = $1", dr_http_mid) == 0

    # ③ 独立服务不可达时：全部适配器方法平滑降级，绝不拖死主链
    def _down_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    down_transport = httpx.MockTransport(_down_handler)
    async with pool.acquire() as conn:
        assert await gallery_runtime_adapter.fetch_media_bytes(
            conn, sa_http_mid, st=remote_st, transport=down_transport,
        ) is None
        assert await gallery_runtime_adapter.batch_refresh_media_urls(
            conn, [sa_http_mid], st=remote_st, transport=down_transport,
        ) == {}
        assert await gallery_runtime_adapter.mirror_song_art_pooled(
            remote_st, image_id=404, raw=sample_png, mime="image/png", title="离线兜底", who="song_art",
            transport=down_transport,
        ) is None
        assert await gallery_runtime_adapter.mirror_drawing(
            conn, remote_st, drawing_id=405, raw=sample_png, mime="image/png", title="离线兜底", who="owner",
            transport=down_transport,
        ) is None
        deg_purge = await gallery_runtime_adapter.purge_media(
            conn, remote_st, gallery_media_ids=[sa_http_mid], transport=down_transport,
        )
        assert deg_purge["purged"] == 0 and deg_purge["gphotos_removed"] is False
        assert await gallery_runtime_adapter.clear_trash_entry(
            conn, kind="draw", local_key="405", st=remote_st, transport=down_transport,
        ) is False
    assert json.dumps(deg_purge, ensure_ascii=False)

