"""接口只用 server.api 一套包装（docs/backend-standard.md 规范 7，2026-11-15 阶段 4）。

- 改数据的请求自动留一条审计（谁、哪个接口、结果状态）；处理函数自己记过的不再补，条数不翻倍。
- 模块用 register_error 注册自己的异常映射，不另写 _auth_guard；内置的年轮、封存、闸门错误各模块都认，
  以前自留地和工坊的 _auth_guard 只接自己的异常，年轮出错会变成 500。"""

from __future__ import annotations

from types import SimpleNamespace

import httpx
import pytest
from starlette.applications import Starlette
from starlette.routing import Route

from hakoniwa import auth, sanctuary, server
from hakoniwa.auth import Principal
from hakoniwa.nenrin import NenrinError


class _Auth:
    def __init__(self, who: Principal):
        self.who = who

    async def principal(self, headers, client_host=None, cookies=None):
        return self.who


class _Gone(LookupError):
    pass


def _app(monkeypatch, pool, who):
    for k, v in (("pool", pool), ("auth", _Auth(who)), ("settings", SimpleNamespace(origin="http://testserver"))):
        monkeypatch.setattr(server.state, k, v, raising=False)
    server.register_error(_Gone, 404, "gone")

    async def quiet(request, who):
        return server._json(200, {"ok": True})

    async def chatty(request, who):
        await server.audit(who, "chatty", {}, {"ok": True})
        return server._json(200, {"ok": True})

    async def gone(request, who):
        raise _Gone("没了")

    async def nenrin_down(request, who):
        raise NenrinError("年轮连不上")

    async def gated(request, who):
        auth.require(who, "secrets")
        return server._json(200, {"ok": True})

    return Starlette(routes=[
        Route("/q", server.api("write")(quiet), methods=["GET", "POST"]),
        Route("/c", server.api("write")(chatty), methods=["POST"]),
        Route("/g", server.api("read")(gone), methods=["POST"]),
        Route("/n", server.api("read")(nenrin_down), methods=["GET"]),
        Route("/s", server.api("read")(gated), methods=["GET"]),
        Route("/silent", server.api("write", audit_writes=False)(quiet), methods=["POST"]),
    ])


@pytest.mark.asyncio(loop_scope="session")
async def test_writes_are_audited_once_and_errors_are_translated(pool, clean, monkeypatch):
    who = Principal("key", "agent", frozenset({"read", "write"}))
    app = _app(monkeypatch, pool, who)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as c:
        assert (await c.get("/q")).status_code == 200          # 读不记
        assert (await c.post("/q")).status_code == 200         # 写自动记一条
        assert (await c.post("/c")).status_code == 200         # 自己记过的不补
        r = await c.post("/g")
        assert r.status_code == 404 and r.json() == {"error": "gone", "detail": "没了"}
        r = await c.get("/n")
        assert r.status_code == 502 and r.json()["error"] == "nenrin"
        r = await c.get("/s")
        assert r.status_code == 403 and r.json() == {"error": "forbidden", "detail": auth.RESOURCE_HINTS["secrets"]}
        assert (await c.post("/silent")).status_code == 200
    async with pool.acquire() as conn:
        rows = [(r["actor"], r["action"], r["result"], r["ok"]) for r in await conn.fetch("SELECT actor, action, result, ok FROM audit_log ORDER BY id")]
    assert rows == [
        ("key:agent", "POST /q", {"status": 200}, True),
        ("key:agent", "chatty", {"ok": True}, True),
        ("key:agent", "POST /g", {"status": 404}, False),
    ]


@pytest.mark.asyncio(loop_scope="session")
async def test_sanctuary_routes_get_the_shared_errors_and_audit(pool, clean, monkeypatch):
    """自留地并进 api() 以后：找不到是 404（模块注册的），年轮这类内置错误也认；改东西留审计。"""
    who = Principal("key", "nijika", frozenset({"read", "write"}))
    for k, v in (("pool", pool), ("auth", _Auth(who)), ("settings", SimpleNamespace(origin="http://testserver"))):
        monkeypatch.setattr(server.state, k, v, raising=False)
    sanctuary.bind(SimpleNamespace(pool=pool, sealer=None, auth=_Auth(who), settings=server.state.settings))
    app = Starlette(routes=sanctuary.routes())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as c:
        r = await c.get("/api/sanctuary/creations/no-such-slug")
        assert r.status_code == 404 and r.json()["error"] == "not_found"
        r = await c.post("/api/sanctuary/creations/movie-scratch/seen")
        assert r.status_code == 200
        r = await c.post("/api/sanctuary/creations", content=b"{bad json", headers={"Content-Type": "application/json"})
        assert r.status_code == 400 and r.json()["error"] == "invalid"
    async with pool.acquire() as conn:
        actions = [(r["action"], r["result"]["status"]) for r in await conn.fetch("SELECT action, result FROM audit_log ORDER BY id")]
    assert actions == [("POST /api/sanctuary/creations/movie-scratch/seen", 200), ("POST /api/sanctuary/creations", 400)]


def test_heartbeat_style_writes_do_not_flood_the_audit_log():
    """2026-11-15 上线后：播放器心跳和页面在哪的上报每几秒一次，自动审计 3 分钟记了 50 条。这两类不改用户数据，不记。"""
    import inspect
    from hakoniwa import music_http, presence
    assert "audit_writes=False" in inspect.getsource(music_http).split("async def api_music_session")[0].rsplit("\n", 2)[-2]
    assert 'api_wrap("write", audit_writes=False)' in inspect.getsource(presence.build_routes)


@pytest.mark.asyncio(loop_scope="session")
async def test_body_parses_empty_and_rejects_bad_or_non_object_json(pool, clean, monkeypatch):
    """规范 7：全站 http_core._body 统一口径——空体返回 {}，坏 JSON/非法 UTF-8/非对象顶层一律 400 invalid。"""
    from hakoniwa import http_core, nijika_bridge, t3_dispatch, together

    who = Principal("owner", "passkey:test", frozenset({"read", "write", "sealed", "nijika"}))
    for k, v in (("pool", pool), ("auth", _Auth(who)), ("settings", SimpleNamespace(origin="http://testserver"))):
        monkeypatch.setattr(server.state, k, v, raising=False)

    async def echo(request, _who):
        return server._json(200, {"body": await server._body(request)})

    app = Starlette(routes=[
        Route("/echo", server.api("write")(echo), methods=["POST"]),
        Route("/auth/view/exchange", server.auth_view_exchange, methods=["POST"]),
        *t3_dispatch.routes(http_core),
        *together.routes(),
        *nijika_bridge.build_routes(),
    ])
    headers_json = {"Content-Type": "application/json", "Origin": "http://testserver"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as c:
        # 1) 空体与纯空白体兼容返回 {}，合法对象正常解析
        assert (await c.post("/echo", headers={"Origin": "http://testserver"})).json() == {"body": {}}
        assert (await c.post("/echo", content=b"  \n\t ", headers=headers_json)).json() == {"body": {}}
        assert (await c.post("/echo", json={"k": 1}, headers={"Origin": "http://testserver"})).json() == {"body": {"k": 1}}

        # 2) 坏 JSON、非法 UTF-8、非对象 JSON 一律 400 invalid
        for raw, expected_detail in (
            (b"{bad json", "合法的 JSON"),
            (b"\xff\xfe", "合法的 JSON"),
            (b"[1, 2]", "JSON 对象"),
            (b'"hello"', "JSON 对象"),
            (b"null", "JSON 对象"),
        ):
            r = await c.post("/echo", content=raw, headers=headers_json)
            assert r.status_code == 400 and r.json()["error"] == "invalid" and expected_detail in r.json()["detail"]

        # 3) server.py 未套 api() 的登录换票入口同样返回 400 invalid（不 500 也不静默吞掉）
        r_auth_bad = await c.post("/auth/view/exchange", content=b"{bad", headers=headers_json)
        assert r_auth_bad.status_code == 400 and r_auth_bad.json()["error"] == "invalid"
        r_auth_arr = await c.post("/auth/view/exchange", content=b"[1]", headers=headers_json)
        assert r_auth_arr.status_code == 400 and r_auth_arr.json()["error"] == "invalid"

        # 4) 收口掉独立 _read_json/_body 副本的模块仍保持统一 400 invalid
        for path in ("/api/dev/auto-merge", "/api/together/talks", "/api/nijika/bridge/poll"):
            r_bad = await c.post(path, content=b"{bad", headers=headers_json)
            assert r_bad.status_code == 400 and r_bad.json()["error"] == "invalid", path
            r_arr = await c.post(path, content=b"[1,2]", headers=headers_json)
            assert r_arr.status_code == 400 and r_arr.json()["error"] == "invalid", path
