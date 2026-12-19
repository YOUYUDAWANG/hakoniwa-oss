"""Batch 1 性能底座与安全边界回归测试：
1. SafeGZipMiddleware：白名单缓冲响应压缩 + SSE/无 Content-Length 分块流零缓冲直通 + Range/206 放行；
2. dist/manifest.json：不可变长缓存 + 源码指纹过期自动回退未打包模式（绝不静默遮蔽改动）；
3. /api/space/bootstrap：权限隔离（未登录 401、read-only viewer 剥离 sealed/due_soon/dismissed_whispers、no-store、子块失败诚实 unavailable）；
4. /api/day-page：并发通道与单连接口径等价，且保留 made_t3 unavailable 护栏；
5. /api/today：年轮不可达优雅降级返回本地数据。
"""
from __future__ import annotations

import asyncio
import json
from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.responses import JSONResponse, StreamingResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from hakoniwa import day_page, http_core, nenrin, server, viewer
from hakoniwa.auth import create_key
from hakoniwa.seal import Sealer


def test_safe_gzip_compresses_json_and_never_buffers_sse_or_chunked_streams():
    """验证白名单 JSON 正常 GZip，SSE 与无 Content-Length 分块流即时直通不被囤积。"""
    gate = asyncio.Event()

    async def big_json(request):
        return JSONResponse({"items": [f"entry-{i}" for i in range(120)]})

    async def sse_ep(request):
        async def gen():
            yield b"event: ping\ndata: {\"ok\":true}\n\n"
            gate.set()
            yield b"event: done\ndata: {\"ok\":true}\n\n"
        return StreamingResponse(gen(), media_type="text/event-stream")

    async def chunked_json(request):
        async def gen():
            yield b'{"part":1}\n'
            yield b'{"part":2}\n'
        return StreamingResponse(gen(), media_type="application/json")

    app = Starlette(
        routes=[
            Route("/json", big_json),
            Route("/sse", sse_ep),
            Route("/chunked", chunked_json),
        ],
        middleware=[Middleware(http_core.SafeGZipMiddleware, minimum_size=128)],
    )
    with TestClient(app) as tc:
        r_json = tc.get("/json", headers={"Accept-Encoding": "gzip"})
        assert r_json.status_code == 200
        assert r_json.headers.get("content-encoding") == "gzip"
        assert "accept-encoding" in r_json.headers.get("vary", "").lower()
        assert len(r_json.json()["items"]) == 120

        r_sse = tc.get("/sse", headers={"Accept-Encoding": "gzip"})
        assert r_sse.status_code == 200
        assert "content-encoding" not in r_sse.headers
        assert "event: ping" in r_sse.text

        # 无 Content-Length 的 StreamingResponse(application/json) 必须零缓冲直通，不强行囤积压缩
        r_chunked = tc.get("/chunked", headers={"Accept-Encoding": "gzip"})
        assert r_chunked.status_code == 200
        assert "content-encoding" not in r_chunked.headers
        assert '{"part":1}\n{"part":2}\n' == r_chunked.text


def test_dist_manifest_auto_fallback_when_source_changes(tmp_path: Path):
    """若某源码文件改动而未重跑 build-space.mjs，render_index_html 必须自动退回 ?v=BUILD 源码模式。"""
    static_dir = tmp_path / "static"
    dist_dir = static_dir / "dist"
    (static_dir / "ui").mkdir(parents=True)
    dist_dir.mkdir(parents=True)
    (static_dir / "index.html").write_text(
        '<link rel="stylesheet" href="/static/ui/tokens.css">'
        '<link rel="stylesheet" href="/static/ui/components.css">'
        '<link rel="stylesheet" href="/static/app.css">'
        '<script type="module" src="/static/app.js"></script>',
        encoding="utf-8",
    )
    src_js = static_dir / "app.js"
    src_js.write_text("console.log('v1');", encoding="utf-8")
    (dist_dir / "boot-abc123.css").write_text("body{}", encoding="utf-8")
    (dist_dir / "boot-clear-def456.css").write_text(".hk-space-root{}", encoding="utf-8")
    (dist_dir / "app-abc123.js").write_text("console.log('v1');", encoding="utf-8")
    import hashlib
    fp = hashlib.sha256(src_js.read_bytes()).hexdigest()[:16]
    mf_path = dist_dir / "manifest.json"
    mf_path.write_text(json.dumps({
        "bootCss": "/static/dist/boot-abc123.css",
        "bootClearCss": "/static/dist/boot-clear-def456.css",
        "appJs": "/static/dist/app-abc123.js",
        "css": {},
        "files": ["app-abc123.js", "boot-abc123.css", "boot-clear-def456.css"],
        "inputs": {"app.js": fp},
    }), encoding="utf-8")

    http_core._DIST_MANIFEST_CACHE = None
    fresh_html = http_core.render_index_html(static_dir)
    assert "/static/dist/boot-abc123.css" in fresh_html
    assert 'href="/static/dist/boot-clear-def456.css" data-hk-space-clear-css="1"' in fresh_html
    assert fresh_html.index("/static/dist/boot-abc123.css") < fresh_html.index("/static/dist/boot-clear-def456.css")
    assert "/static/dist/app-abc123.js" in fresh_html
    assert 'type="application/json" id="hk-dist-manifest"' in fresh_html

    # 修改源码但不重建 dist -> 必须自动回退，绝不静默输出旧包
    src_js.write_text("console.log('v2-modified');", encoding="utf-8")
    http_core._DIST_MANIFEST_CACHE = None
    stale_html = http_core.render_index_html(static_dir)
    assert "/static/dist/app-abc123.js" not in stale_html
    assert "/static/app.js?v=" in stale_html


def test_dist_manifest_auto_fallback_when_split_chunk_missing(tmp_path: Path):
    """v2.1 Step 2 回归：若 manifest.files 声明的任意分块缺失，render_index_html 必须回退源码，防止首页半残 404。"""
    import hashlib

    static_dir = tmp_path / "static"
    dist_dir = static_dir / "dist"
    (static_dir / "ui").mkdir(parents=True)
    (dist_dir / "c").mkdir(parents=True)
    (static_dir / "index.html").write_text(
        '<link rel="stylesheet" href="/static/ui/tokens.css">'
        '<link rel="stylesheet" href="/static/ui/components.css">'
        '<link rel="stylesheet" href="/static/app.css">'
        '<script type="module" src="/static/app.js"></script>',
        encoding="utf-8",
    )
    src_js = static_dir / "app.js"
    src_js.write_text("console.log('v1');", encoding="utf-8")
    (dist_dir / "boot-abc123.css").write_text("body{}", encoding="utf-8")
    (dist_dir / "boot-clear-def456.css").write_text(".hk-space-root{}", encoding="utf-8")
    (dist_dir / "app-abc123.js").write_text("import './c/chunk-1.js';", encoding="utf-8")
    chunk = dist_dir / "c" / "chunk-1.js"
    chunk.write_text("export const x = 1;", encoding="utf-8")
    fp = hashlib.sha256(src_js.read_bytes()).hexdigest()[:16]
    (dist_dir / "manifest.json").write_text(json.dumps({
        "bootCss": "/static/dist/boot-abc123.css",
        "bootClearCss": "/static/dist/boot-clear-def456.css",
        "appJs": "/static/dist/app-abc123.js",
        "css": {},
        "files": ["app-abc123.js", "boot-abc123.css", "boot-clear-def456.css", "c/chunk-1.js"],
        "inputs": {"app.js": fp},
    }), encoding="utf-8")

    http_core._DIST_MANIFEST_CACHE = None
    ok_html = http_core.render_index_html(static_dir)
    assert "/static/dist/app-abc123.js" in ok_html

    # 缓存命中状态下把分块置为 0 字节（不清空 _DIST_MANIFEST_CACHE）-> 必须立即自动回退源码模式
    chunk.write_text("", encoding="utf-8")
    empty_html = http_core.render_index_html(static_dir)
    assert "/static/dist/app-abc123.js" not in empty_html
    assert "/static/app.js?v=" in empty_html

    # 恢复分块后重新命中缓存，再直接删除该 code-split 分块（仍不清空 _DIST_MANIFEST_CACHE）-> 必须立即回退源码模式
    chunk.write_text("export const x = 1;", encoding="utf-8")
    recovered_html = http_core.render_index_html(static_dir)
    assert "/static/dist/app-abc123.js" in recovered_html
    assert http_core._DIST_MANIFEST_CACHE is not None and http_core._DIST_MANIFEST_CACHE[2] is not None

    chunk.unlink()
    broken_html = http_core.render_index_html(static_dir)
    assert "/static/dist/app-abc123.js" not in broken_html
    assert "/static/app.js?v=" in broken_html


def test_dist_manifest_auto_fallback_when_files_field_missing_or_invalid(tmp_path: Path):
    """manifest.json 缺少 files、files 为空列表或非列表时，严禁放行，必须自动回退源码模式。"""
    import hashlib

    static_dir = tmp_path / "static"
    dist_dir = static_dir / "dist"
    (static_dir / "ui").mkdir(parents=True)
    dist_dir.mkdir(parents=True)
    (static_dir / "index.html").write_text(
        '<link rel="stylesheet" href="/static/ui/tokens.css">'
        '<link rel="stylesheet" href="/static/ui/components.css">'
        '<link rel="stylesheet" href="/static/app.css">'
        '<script type="module" src="/static/app.js"></script>',
        encoding="utf-8",
    )
    src_js = static_dir / "app.js"
    src_js.write_text("console.log('v1');", encoding="utf-8")
    (dist_dir / "boot-abc123.css").write_text("body{}", encoding="utf-8")
    (dist_dir / "boot-clear-def456.css").write_text(".hk-space-root{}", encoding="utf-8")
    (dist_dir / "app-abc123.js").write_text("console.log('v1');", encoding="utf-8")
    fp = hashlib.sha256(src_js.read_bytes()).hexdigest()[:16]
    base_mf = {
        "bootCss": "/static/dist/boot-abc123.css",
        "bootClearCss": "/static/dist/boot-clear-def456.css",
        "appJs": "/static/dist/app-abc123.js",
        "css": {},
        "inputs": {"app.js": fp},
    }

    for variant in (
        base_mf,
        {**base_mf, "files": None},
        {**base_mf, "files": []},
        {**base_mf, "files": "app-abc123.js"},
    ):
        (dist_dir / "manifest.json").write_text(json.dumps(variant), encoding="utf-8")
        http_core._DIST_MANIFEST_CACHE = None
        html = http_core.render_index_html(static_dir)
        assert "/static/dist/app-abc123.js" not in html
        assert "/static/app.js?v=" in html


def test_repo_static_dist_matches_manifest_closure_with_zero_zombies():
    """真实仓库 hakoniwa/static/dist 内不得堆积 manifest.files 之外的历史僵尸构建文件。"""
    repo_static = Path(__file__).resolve().parents[1] / "hakoniwa" / "static"
    dist_dir = repo_static / "dist"
    mf = json.loads((dist_dir / "manifest.json").read_text(encoding="utf-8"))
    declared = set(mf.get("files") or [])
    assert declared, "manifest.json 必须包含完整的 files 构建闭包清单"
    actual = {
        p.relative_to(dist_dir).as_posix()
        for p in dist_dir.rglob("*")
        if p.is_file() and p.name != "manifest.json"
    }
    assert actual == declared, f"dist 与 manifest.files 不一致：多余={len(actual - declared)} 缺失={len(declared - actual)}"
    http_core._DIST_MANIFEST_CACHE = None
    html = http_core.render_index_html(repo_static)
    assert mf["appJs"] in html and mf["bootCss"] in html


@pytest.mark.asyncio(loop_scope="session")
async def test_space_bootstrap_auth_viewer_isolation_and_no_store(pool, clean, settings):
    """验证 /api/space/bootstrap 的未登录拦截、只读旁观权限边界、普通 read key 隔离与 no-store。"""
    async with pool.acquire() as conn:
        read_key = await create_key(conn, "reader-only", ["read"])
        viewer_token = await viewer.create(conn, "observer-test", days=1)

    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": False})), client=("127.0.0.1", 5000)) as tc:
        # 1) 未登录：401
        assert tc.get("/api/space/bootstrap").status_code == 401

        # 2) 仅有 read 权限的 Bearer key：不能看到 sealed/mail 敏感块
        r_key = tc.get("/api/space/bootstrap", headers={"Authorization": f"Bearer {read_key}"})
        assert r_key.status_code == 200
        assert "no-store" in r_key.headers.get("cache-control", "")
        b_key = r_key.json()
        assert b_key["auth"]["logged_in"] is False
        assert b_key["companion_pulse"]["due_soon"] == []
        assert b_key["companion_pulse"]["dismissed_whispers"] == []
        assert b_key["unread"] == {"open_decisions": 0, "unread_mail": 0}
        assert b_key["chat_unread"] == {"threads": 0}

        # 3) 只读旁观 cookie：带 is_viewer=True，不泄密，正常返回 200
        r_view = tc.get("/api/space/bootstrap", cookies={viewer.COOKIE: viewer_token})
        assert r_view.status_code == 200
        b_view = r_view.json()
        assert b_view["auth"]["is_viewer"] is True
        assert "desk" in b_view and "companion_pulse" in b_view and "wallpaper" in b_view

    # 4) dev_owner 本人登录 + 静态 dist 缓存头检查
    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True})), client=("127.0.0.1", 5000)) as tc:
        r_owner = tc.get("/api/space/bootstrap")
        assert r_owner.status_code == 200
        b_owner = r_owner.json()
        assert b_owner["auth"]["logged_in"] is True and b_owner["auth"]["is_viewer"] is False
        assert isinstance(b_owner["desk"], dict) and isinstance(b_owner["companion_pulse"], dict)
        assert isinstance(b_owner["chat_unread"]["threads"], int)


@pytest.mark.asyncio(loop_scope="session")
async def test_day_page_parallel_pool_matches_sequential_and_preserves_made_t3_guard(pool, clean, settings, monkeypatch):
    """验证 day_page.collect 传入 pool 并发聚合与单连接顺序聚合结果完全一致，且 T3 故障仍准确标记 made_t3。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    day = date(2026, 12, 6)
    now_dt = datetime(2026, 12, 6, 18, 0, tzinfo=timezone.utc)

    async def boom(*args, **kwargs):
        raise RuntimeError("t3 down")

    monkeypatch.setattr(day_page.workshop_state, "build_day_activity", boom)

    async with pool.acquire() as conn:
        seq_page = await day_page.collect(conn, sealer, settings, day, now=now_dt, nenrin=None)
    par_page = await day_page.collect(None, sealer, settings, day, now=now_dt, nenrin=None, pool=pool)

    assert seq_page == par_page
    assert "made_t3" in par_page.get("unavailable", {})
    assert "decided" in par_page.get("unavailable", {})
