"""接口：要登录；卡片只给本人和 sealed；回答卡片只有本人；年轮挂了回 502。"""

from __future__ import annotations

import httpx
import pytest
from pydantic import SecretStr
from starlette.testclient import TestClient

from hakoniwa import loop, nenrin, probe, server
from hakoniwa.auth import create_key

from fakes import FakeHub, FakeNenrin


@pytest.fixture
def wired(monkeypatch):
    fake, hub = FakeNenrin(), FakeHub()
    real_n, real_l = nenrin.NenrinClient, loop.LoopClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real_n(s, transport=httpx.MockTransport(fake.handler)))
    monkeypatch.setattr(loop, "LoopClient", lambda s: real_l(s, transport=httpx.MockTransport(hub.handler)))

    async def fake_probe(values, **kw):
        return {v: {"state": "up", "status": 200, "ms": 5, "url": "https://" + v} for v in values}
    monkeypatch.setattr(probe, "probe", fake_probe)
    return fake, hub


@pytest.mark.asyncio(loop_scope="session")
async def test_pages_need_login_and_cards_need_owner(pool, clean, settings, wired):
    fake, hub = wired
    async with pool.acquire() as c:
        reader = await create_key(c, "reader", ["read"])
        sealer = await create_key(c, "butler", ["read", "write", "sealed"])
        await loop.store_card(c, {"id": 5, "version": 1, "kind": "ask", "state": "open", "title": "重启吗？", "text": "", "options": ["重启", "先别"]})
    s = settings.model_copy(update={"loop_url": "http://hub.test", "loop_channel_key": SecretStr("ch"), "watch_interval_seconds": 3600})
    with TestClient(server.build_app(s)) as tc:
        assert tc.get("/").status_code == 200 and "箱庭" in tc.get("/").text
        assert tc.get("/static/space/space-shell.js").headers["cache-control"] == "no-cache"  # 回归：部署后浏览器还在用缓存的旧模块
        html = tc.get("/").text
        assert ("/static/app.css?v=" in html) or ("/static/dist/boot-" in html)  # 回归：部署后必须带版本号或内容哈希破除旧样式缓存
        assert tc.get("/health").json()["ok"]
        assert tc.get("/api/today").status_code == 401
        r = tc.get("/api/today", headers={"Authorization": f"Bearer {reader}"})
        assert r.status_code == 200, r.text
        j = r.json()
        assert [n["id"] for n in j["waiting"]] == [11] and j["cards"] == [] and j["soon"][0]["name"] == "ChatGPT Team"
        assert j["stale_projects"] == ["旧项目"]
        assert tc.get("/api/today", headers={"Authorization": f"Bearer {sealer}"}).json()["cards"][0]["id"] == 5
        assert tc.get("/api/projects", headers={"Authorization": f"Bearer {reader}"}).json()["archived"] == 1
        res = tc.get("/api/resources", headers={"Authorization": f"Bearer {reader}"}).json()
        assert res["machines"][0]["name"] == "OCI"
        p = tc.get("/api/probe?url=https://evil.example", headers={"Authorization": f"Bearer {reader}"}).json()
        assert set(p["results"]) == {"nenrin.example.com", "comfy.example.com", "cpa.example.com"}  # 只探登记过的，类型记错的也算
        # 回答卡片：key 再大也不行，只有本人
        assert tc.post("/api/cards/5/answer", json={"choice": 0}, headers={"Authorization": f"Bearer {sealer}"}).status_code == 403
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT count(*) FROM probe_history") == 3
        assert await c.fetchval("SELECT count(*) FROM audit_log WHERE actor='key:reader'") >= 4


@pytest.mark.asyncio(loop_scope="session")
async def test_owner_answers_cards_through_the_hub(pool, clean, settings, wired):
    fake, hub = wired
    async with pool.acquire() as c:
        await loop.store_card(c, {"id": 8, "version": 1, "kind": "ask", "state": "open", "title": "续不续？", "text": "", "options": ["续", "不续"]})
    s = settings.model_copy(update={"dev_owner": True, "loop_url": "http://hub.test", "loop_channel_key": SecretStr("ch"), "watch_interval_seconds": 3600,
                                    "owner_name": "tester"})
    with TestClient(server.build_app(s), client=("127.0.0.1", 5000)) as tc:
        assert tc.post("/api/cards/8/answer", json={"choice": "续"}).status_code == 400
        assert tc.post("/api/cards/99/answer", json={"choice": 0}).status_code == 404
        r = tc.post("/api/cards/8/answer", json={"choice": 1})
        assert r.status_code == 200, r.text
    assert hub.posts("/v1/cards/8/answer") == [{"by": "tester", "ref": "hakoniwa-8", "choice": 1}]   # loop_answerer 空着时报称呼


@pytest.mark.asyncio(loop_scope="session")
async def test_nenrin_down_is_a_502_not_a_crash(pool, clean, settings, monkeypatch):
    def down(req):
        raise httpx.ConnectError("refused", request=req)
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(down)))
    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True})), client=("127.0.0.1", 5000)) as tc:
        r = tc.get("/api/today")
    assert r.status_code == 200
    body = r.json()
    assert body["nenrin_unavailable"] is True and "年轮连不上" in body.get("nenrin_error", "")
    assert isinstance(body["cards"], list) and isinstance(body["events"], list)


@pytest.mark.asyncio(loop_scope="session")
async def test_old_domain_pages_redirect_but_api_and_mcp_keep_working(pool, clean, settings, wired):
    """2026-11-07 改名换域名：hakoniwa.example.org 上的网页 301 到 alife.example.org（通行密钥绑新域名），
    接口、MCP、健康检查不跳，中台、采集器和还没改地址的客户端照常能用。"""
    s = settings.model_copy(update={"origin": "https://alife.example.org", "legacy_hosts": "hakoniwa.example.org",
                                    "allowed_hosts": "testserver,alife.example.org,hakoniwa.example.org"})
    old = {"Host": "hakoniwa.example.org"}
    with TestClient(server.build_app(s)) as tc:
        r = tc.get("/?x=1", headers=old, follow_redirects=False)
        assert r.status_code == 301 and r.headers["location"] == "https://alife.example.org/?x=1"
        assert tc.get("/static/app.js", headers=old, follow_redirects=False).headers["location"] == "https://alife.example.org/static/app.js"
        assert tc.get("/health", headers=old).status_code == 200
        assert tc.get("/api/today", headers=old, follow_redirects=False).status_code == 401   # 接口不跳，照常要登录
        r = tc.post("/mcp", headers=old | {"Accept": "application/json, text/event-stream"}, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, follow_redirects=False)
        assert r.status_code == 401                                                           # MCP 不跳，照常要 key
        assert tc.get("/", headers={"Host": "alife.example.org"}, follow_redirects=False).status_code == 200


def test_apple_app_site_association_names_the_phone_mac_and_music_apps(monkeypatch):
    """手机箱庭、Mac 外壳、音栖、书箱与影厅使用同一域名的通行密钥。"""
    from starlette.applications import Starlette
    from starlette.routing import Route

    app = Starlette(routes=[Route("/.well-known/apple-app-site-association", server.apple_app_site_association)])
    monkeypatch.setattr(server.state, "settings", server.Settings(
        _env_file=None, ios_team_id="TEAM123456", ios_bundle_id="org.example.phone",
        mac_bundle_id="org.example.mac", ios_music_bundle_id="org.example.music",
        ios_books_bundle_id="org.example.books", mac_books_bundle_id="org.example.booksmac",
        mac_cinema_bundle_id="org.example.cinema",
        mac_gallery_bundle_id="org.example.gallery",
        mac_mail_bundle_id="org.example.mail",
    ), raising=False)
    with TestClient(app) as tc:
        r = tc.get("/.well-known/apple-app-site-association")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/json")
    assert r.json() == {"webcredentials": {"apps": [
        "TEAM123456.org.example.phone", "TEAM123456.org.example.mac",
        "TEAM123456.org.example.music", "TEAM123456.org.example.books",
        "TEAM123456.org.example.booksmac",
        "TEAM123456.org.example.cinema", "TEAM123456.org.example.gallery",
        "TEAM123456.org.example.mail",
    ]}}
    monkeypatch.setattr(server.state, "settings", server.Settings(
        _env_file=None, ios_team_id="TEAM123456", ios_music_bundle_id="org.example.music",
        ios_books_bundle_id="", mac_books_bundle_id="", mac_cinema_bundle_id="", mac_gallery_bundle_id="", mac_mail_bundle_id="",
    ))
    with TestClient(app) as tc:
        assert tc.get("/.well-known/apple-app-site-association").json() == {"webcredentials": {"apps": ["TEAM123456.org.example.music"]}}
    # 没配团队（默认）就不发这个文件
    monkeypatch.setattr(server.state, "settings", server.Settings(_env_file=None))
    with TestClient(app) as tc:
        assert tc.get("/.well-known/apple-app-site-association").status_code == 404


def test_static_relative_imports_all_exist():
    """2026-11-07：app.js 引用了从没建过的 views/trajectory.js，一个模块加载失败，整个网页卡在「读取中」，
    几个会话轮流部署都没发现。静态脚本里的相对 import 都要指向真有的文件。"""
    import re
    from pathlib import Path
    static = Path(server.STATIC)
    missing = []
    for js in static.rglob("*.js"):
        for spec in re.findall(r"""(?:^|\n)\s*import\s[^;]*?from\s+['"](\.{1,2}/[^'"]+)['"]""", js.read_text(encoding="utf-8")):
            target = (js.parent / spec.split("?")[0]).resolve()
            if not target.exists():
                missing.append(f"{js.relative_to(static)} -> {spec}")
    assert missing == []


@pytest.mark.asyncio
async def test_static_fuse_io_error_returns_503_instead_of_500(tmp_path, monkeypatch):
    """回归（2026-11-19）：static/nijika 指向 /mnt/s10 挂载，FUSE 偶发 I/O 错误时应返回可恢复的不缓存 503，
    而不是把 OSError 直接冒泡成未捕获的 ASGI 500 堆栈；普通缺失文件仍保持 404。"""
    import json
    from starlette.exceptions import HTTPException as StarletteHTTPException

    static = server.Static(directory=str(tmp_path), follow_symlink=True)
    scope = {"type": "http", "method": "GET"}

    with pytest.raises(StarletteHTTPException) as exc_404:
        await static.get_response("missing.json", scope)
    assert exc_404.value.status_code == 404

    def _boom(_path: str):
        raise OSError(5, "Input/output error")

    monkeypatch.setattr(static, "lookup_path", _boom)
    resp = await static.get_response("nijika/atlas/manifest.json", scope)
    assert resp.status_code == 503
    assert resp.headers["cache-control"] == "no-cache"
    assert resp.headers["cdn-cache-control"] == "no-store"
    assert json.loads(resp.body.decode("utf-8"))["error"] == "storage_unavailable"
