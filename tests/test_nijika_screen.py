"""助手的屏幕接进箱庭（hakoniwa/nijika_screen.py）：对着一个假的 Hermes 屏幕接口测转发。

假接口照 Hermes 的真实行为写（2026-11-15 在她机器上实测过的那几样）：`/api/ws` 是 JSON-RPC，先推一条事件再答；
viewer_id 按连接发；`/api/display/ws` 认一次性票据，票据不对时先接受再用 4401 关。
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import secrets
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
import uvicorn
import websockets
from pydantic import SecretStr
from starlette.applications import Starlette
from starlette.routing import WebSocketRoute

from hakoniwa import nenrin, nijika_screen, server
from hakoniwa.auth import create_key

from fakes import FakeNenrin

TOKEN = "screen-token-for-tests"
ORIGIN = "https://alife.example.org"


class FakeHermes:
    """她机器上那个只听本机的屏幕接口。"""

    def __init__(self) -> None:
        self.running = True
        self.lease = {"holder": "agent", "viewer_hash": None, "since": 1.0}
        self.tickets: set[str] = set()
        self.rpc_connections = 0
        self.typed: list[bytes] = []          # 画面通道里浏览器发来的字节
        self.viewer_close_codes: list[int] = []
        self.port = 0
        self._server = None

    async def __aenter__(self) -> "FakeHermes":
        self._server = await websockets.serve(self._handle, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]
        return self

    async def __aexit__(self, *exc) -> None:
        self._server.close()
        await self._server.wait_closed()

    @property
    def url(self) -> str:
        return f"ws://127.0.0.1:{self.port}"

    def _status(self) -> dict:
        return {"profile": "default", "supported": True, "installed": True, "running": self.running, "pid": 4242,
                "display": ":20", "socket": "/srv/niji/.hermes/bot-desktop/rfb.sock", "geometry": "1440x900",
                "browser": "/opt/chromium/chrome", "blocker": None, "memory_available_mb": 5000, "lease": dict(self.lease)}

    async def _handle(self, ws) -> None:
        url = urlparse(ws.request.path)
        q = parse_qs(url.query)
        if url.path == "/api/ws":
            if q.get("token") != [TOKEN]:
                await ws.close(code=4401)
                return
            await self._rpc(ws)
        elif url.path == "/api/display/ws":
            await self._viewer(ws, (q.get("display_ticket") or [""])[0])

    async def _rpc(self, ws) -> None:
        self.rpc_connections += 1
        minted: set[str] = set()
        await ws.send(json.dumps({"jsonrpc": "2.0", "method": "event", "params": {"type": "gateway.ready", "payload": {}}}))
        async for raw in ws:
            req = json.loads(raw)
            method, params, rid = req["method"], req.get("params") or {}, req["id"]

            def ok(result: dict) -> str:
                return json.dumps({"jsonrpc": "2.0", "id": rid, "result": result})

            def err(message: str, code: str = "") -> str:
                return json.dumps({"jsonrpc": "2.0", "id": rid, "error": {"code": 5300, "message": message, "data": {"code": code} if code else {}}})

            if method == "display.status":
                await ws.send(ok(self._status()))
            elif method == "display.start":
                self.running = True
                await ws.send(ok(self._status()))
            elif method == "display.thumbnail":
                held = self.lease["holder"] == "human"
                await ws.send(ok({"data_url": None, "suppressed": "human_has_control"} if held else {"data_url": "data:image/jpeg;base64,AAAA"}))
            elif method == "display.observe":
                if not self.running:
                    await ws.send(err("this profile's Bot Desktop is not running; call display.start first"))
                    continue
                vid = params.get("viewer_id") if params.get("viewer_id") in minted else secrets.token_urlsafe(8)
                minted.add(vid)
                ticket = secrets.token_urlsafe(8)
                self.tickets.add(ticket)
                await ws.send(ok({**self._status(), "ticket": ticket, "path": "/api/display/ws", "viewer_id": vid}))
            elif method == "display.lease.acquire":
                if params.get("viewer_id") not in minted:
                    await ws.send(err("viewer_id was not minted for this connection", "viewer_mismatch"))
                    continue
                self.lease = {"holder": "human", "viewer_hash": nijika_screen.viewer_hash(params["viewer_id"]), "since": 2.0}
                await ws.send(json.dumps({"jsonrpc": "2.0", "method": "event", "params": {"type": "display.lease", "payload": {}}}))
                await ws.send(ok({"lease": dict(self.lease)}))
            elif method == "display.lease.release":
                if not params.get("force") and params.get("viewer_id") not in minted:
                    await ws.send(err("viewer_id was not minted for this connection", "viewer_mismatch"))
                    continue
                self.lease = {"holder": "agent", "viewer_hash": None, "since": 3.0}
                await ws.send(ok({"lease": dict(self.lease)}))
            else:
                await ws.send(json.dumps({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": "method not found"}}))

    async def _viewer(self, ws, ticket: str) -> None:
        if ticket not in self.tickets:
            await ws.close(code=4401, reason="display ticket missing, expired or used")
            return
        self.tickets.discard(ticket)   # 一次性
        await ws.send(b"RFB 003.008\n")
        try:
            async for data in ws:
                self.typed.append(data)
                await ws.send(b"echo:" + data)
        finally:
            self.viewer_close_codes.append(ws.close_code or 0)


@contextlib.asynccontextmanager
async def running(settings, monkeypatch, url: str = "", owner: bool = True):
    fake, real = FakeNenrin(), nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    app = server.build_app(settings.model_copy(update={"dev_owner": owner, "nijika_screen_url": url,
                                                       "nijika_screen_token": SecretStr(TOKEN if url else "")}))
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 5000)), base_url="http://testserver") as ac:
            try:
                yield ac
            finally:
                await nijika_screen.link().close()


@pytest.mark.asyncio(loop_scope="session")
async def test_status_says_so_when_not_configured_or_unreachable(pool, clean, settings, monkeypatch):
    """没配、连不上，都照实说，带采样时间；不回落成看起来正常的状态（后端规范第 1 条）。"""
    async with running(settings, monkeypatch) as ac:
        out = (await ac.get("/api/nijika/screen")).json()
        assert out["configured"] is False and out["reachable"] is False and out["sampled_at"] and "running" not in out
    async with running(settings, monkeypatch, url="ws://127.0.0.1:1") as ac:      # 配了但那头没人
        r = await ac.get("/api/nijika/screen")
        out = r.json()
        assert r.status_code == 200 and out["configured"] is True and out["reachable"] is False and out["detail"] and "running" not in out
        assert (await ac.post("/api/nijika/screen/observe", json={})).status_code == 502
        assert (await ac.get("/api/nijika/screen/thumbnail")).status_code == 502


@pytest.mark.asyncio(loop_scope="session")
async def test_watch_take_over_and_hand_back(pool, clean, settings, monkeypatch):
    async with FakeHermes() as h, running(settings, monkeypatch, url=h.url) as ac:
        st = (await ac.get("/api/nijika/screen")).json()
        assert st["reachable"] and st["running"] and st["geometry"] == "1440x900" and st["lease"] == {"holder": "agent", "since": 1.0, "mine": False}
        assert "socket" not in st and "pid" not in st                              # 机器上的细节不给页面
        assert (await ac.get("/api/nijika/screen/thumbnail")).json()["data_url"].startswith("data:image/jpeg")

        ob = (await ac.post("/api/nijika/screen/observe", json={})).json()
        vid = ob["viewer_id"]
        assert ob["ticket"] in h.tickets and ob["ws_path"] == "/api/nijika/screen/ws" and vid

        took = await ac.post("/api/nijika/screen/take", json={"viewer_id": vid})
        assert took.status_code == 200 and took.json()["lease"]["holder"] == "human" and took.json()["lease"]["mine"] is True
        assert (await ac.get(f"/api/nijika/screen?viewer_id={vid}")).json()["lease"]["mine"] is True
        assert (await ac.get("/api/nijika/screen")).json()["lease"]["mine"] is False     # 别的窗口看到的是「有人在控制」，不是自己
        thumb = (await ac.get("/api/nijika/screen/thumbnail")).json()
        assert thumb["data_url"] is None and thumb["suppressed"] == "human_has_control"   # 接管时不出缩略图，原因照实带回

        back = await ac.post("/api/nijika/screen/release", json={"viewer_id": vid})
        assert back.status_code == 200 and back.json()["lease"] == {"holder": "agent", "since": 3.0, "mine": False}
        assert (await ac.post("/api/nijika/screen/take", json={})).status_code == 400
        assert h.rpc_connections == 1                                               # 几次调用共用一条连接
        async with pool.acquire() as c:
            acts = [r["action"] for r in await c.fetch("SELECT action FROM audit_log WHERE action LIKE 'nijika_screen_%' ORDER BY id")]
        assert acts == ["nijika_screen_take", "nijika_screen_release"]            # 接管、交还留审计


@pytest.mark.asyncio(loop_scope="session")
async def test_stale_viewer_id_is_refused_and_force_hand_back_still_works(pool, clean, settings, monkeypatch):
    """到 Hermes 的连接重连以后旧的 viewer_id 作废：接管回 410 让页面重新打开；交还可以强制（只有本人进得来）。"""
    async with FakeHermes() as h, running(settings, monkeypatch, url=h.url) as ac:
        vid = (await ac.post("/api/nijika/screen/observe", json={})).json()["viewer_id"]
        assert (await ac.post("/api/nijika/screen/take", json={"viewer_id": vid})).status_code == 200
        await nijika_screen.link().close()                                          # 连接断了
        r = await ac.post("/api/nijika/screen/take", json={"viewer_id": vid})
        assert r.status_code == 410 and r.json()["error"] == "viewer_mismatch"
        assert (await ac.post("/api/nijika/screen/release", json={"viewer_id": vid})).status_code == 410
        forced = await ac.post("/api/nijika/screen/release", json={"force": True})
        assert forced.status_code == 200 and forced.json()["lease"]["holder"] == "agent"
        assert h.rpc_connections == 2


@pytest.mark.asyncio(loop_scope="session")
async def test_screen_that_is_off_says_so_and_can_be_started(pool, clean, settings, monkeypatch):
    async with FakeHermes() as h, running(settings, monkeypatch, url=h.url) as ac:
        h.running = False
        assert (await ac.get("/api/nijika/screen")).json()["running"] is False
        r = await ac.post("/api/nijika/screen/observe", json={})
        assert r.status_code == 409 and r.json()["error"] == "screen" and "not running" in r.json()["detail"]
        assert (await ac.post("/api/nijika/screen/start")).json()["running"] is True


@pytest.mark.asyncio(loop_scope="session")
async def test_only_the_owner_can_see_or_touch_her_screen(pool, clean, settings, monkeypatch):
    async with pool.acquire() as c:
        big = await create_key(c, "butler", ["read", "write", "sealed"])
    async with FakeHermes() as h, running(settings, monkeypatch, url=h.url, owner=False) as ac:
        paths = [("GET", "/api/nijika/screen"), ("GET", "/api/nijika/screen/thumbnail"), ("POST", "/api/nijika/screen/start"),
                 ("POST", "/api/nijika/screen/observe"), ("POST", "/api/nijika/screen/take"), ("POST", "/api/nijika/screen/release")]
        for method, path in paths:
            assert (await ac.request(method, path)).status_code == 401, path
            r = await ac.request(method, path, headers={"Authorization": f"Bearer {big}"}, json={} if method == "POST" else None)
            assert r.status_code == 403, path                                       # key 再大也不行
        assert h.rpc_connections == 0 and h.tickets == set()


# ---------- 画面通道 ----------

@contextlib.asynccontextmanager
async def ws_app(monkeypatch, upstream: str):
    """只带画面通道那一条路由的小应用，真的起在一个端口上（httpx 的 ASGI 传输不支持 WebSocket）。"""
    monkeypatch.setattr(server.state, "settings", server.Settings(origin=ORIGIN, nijika_screen_url=upstream,
                                                                  nijika_screen_token=SecretStr(TOKEN)), raising=False)
    app = Starlette(routes=[WebSocketRoute(nijika_screen.WS_PATH, nijika_screen.ws_screen)])
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_config=None, lifespan="off"))
    task = asyncio.create_task(srv.serve())
    for _ in range(200):
        if srv.started:
            break
        await asyncio.sleep(0.01)
    port = srv.servers[0].sockets[0].getsockname()[1]
    try:
        yield f"ws://127.0.0.1:{port}{nijika_screen.WS_PATH}"
    finally:
        srv.should_exit = True
        await task


@pytest.mark.asyncio(loop_scope="session")
async def test_picture_and_input_pass_through_and_closing_the_window_reaches_hermes(monkeypatch):
    async with FakeHermes() as h, ws_app(monkeypatch, h.url) as url:
        h.tickets.add("tk1")
        async with websockets.connect(f"{url}?display_ticket=tk1", origin=ORIGIN) as v:
            assert await asyncio.wait_for(v.recv(), 3) == b"RFB 003.008\n"       # 画面：Hermes -> 浏览器
            await v.send(b"\x04key")                                              # 输入：浏览器 -> Hermes（放不放行由 Hermes 的租约闸门判）
            assert await asyncio.wait_for(v.recv(), 3) == b"echo:\x04key"
        for _ in range(100):
            if h.viewer_close_codes:
                break
            await asyncio.sleep(0.01)
        assert h.typed == [b"\x04key"] and h.viewer_close_codes == [1000]          # 关窗口是 1000：Hermes 据此把控制权交还给她


@pytest.mark.asyncio(loop_scope="session")
async def test_ambiguous_close_is_never_reported_as_a_clean_one(monkeypatch):
    """不带关闭码的关闭和连接直接掉线，在这一层看到的是同一个码，分不出来：都不能告诉 Hermes「窗口关了」（1000），
    不然合上电脑时她会接着动人登录到一半的屏幕。控制权靠页面离开时明说交还（见下一条）。"""
    async with FakeHermes() as h, ws_app(monkeypatch, h.url) as url:
        h.tickets.add("tk-drop")
        v = await websockets.connect(f"{url}?display_ticket=tk-drop", origin=ORIGIN)
        assert await asyncio.wait_for(v.recv(), 3) == b"RFB 003.008\n"
        v.transport.abort()                                                     # 连接直接断掉，没有关闭帧
        for _ in range(300):
            if h.viewer_close_codes:
                break
            await asyncio.sleep(0.01)
        assert h.viewer_close_codes and h.viewer_close_codes[0] not in (1000, 1001)


def test_page_hands_back_explicitly_when_leaving_and_can_force_hand_back():
    """2026-11-15 实测的 bug：接手以后切到别的页，控制权没还给她（noVNC 断开不带关闭码，Hermes 当成掉线）。
    页面离开时自己调 release（2026-11-23 起带 outcome='leave'，只放租约绝不误发「他登好了」）；
    别处留下的接管（关了标签页、另一个窗口）能在这一页强制交还；登录等待态支持「登好了 / 登不了」双出口。"""
    from pathlib import Path
    src = (Path(server.__file__).parent / "static" / "space" / "screen-view.js").read_text(encoding="utf-8")
    stop = src[src.index("function stop()"):src.index("function start()")]
    assert "/api/nijika/screen/release" in stop and stop.index("release") < stop.index("dropRfb()")
    assert "outcome: 'leave'" in stop
    assert "pagehide" in src and "keepalive" in src
    assert "force: true" in src and "另一个窗口在操作" in src
    assert "登好了，交还继续" in src and "登不了，先取消" in src and "outcome: 'aborted'" in src


@pytest.mark.asyncio(loop_scope="session")
async def test_release_outcome_separates_leave_abort_and_logged_in(pool, clean, settings, monkeypatch):
    """回归（2026-11-23 云盘转存事故）：切页离开（leave）与登不了取消（aborted）绝不误发「他登好了」唤醒后台；
    仅 logged_in 触发恢复，且入队的 agent_note 带 actor='owner' 保持 trusted_input=True。"""
    async with FakeHermes() as h, running(settings, monkeypatch, url=h.url) as ac:
        async with pool.acquire() as c:
            await nijika_screen.wait_for_login(c, "Google Drive", "继续转存文件")

        ob = (await ac.post("/api/nijika/screen/observe", json={})).json()
        assert ob["login_wait"]["site"] == "Google Drive"
        vid = ob["viewer_id"]
        assert (await ac.post("/api/nijika/screen/take", json={"viewer_id": vid})).status_code == 200

        # 1. 切页离开：释放租约，保留 login_wait，绝不往 nijika_inbox 入队
        left = (await ac.post("/api/nijika/screen/release", json={"viewer_id": vid, "outcome": "leave"})).json()
        assert left["outcome"] == "leave" and "resumed" not in left and left["login_wait"]["site"] == "Google Drive"
        async with pool.acquire() as c:
            assert await c.fetchval("SELECT count(*) FROM nijika_inbox") == 0

        # 2. 点「登不了，先取消」：释放租约并清除 login_wait，仍不入队
        assert (await ac.post("/api/nijika/screen/take", json={"viewer_id": vid})).status_code == 200
        aborted = (await ac.post("/api/nijika/screen/release", json={"viewer_id": vid, "outcome": "aborted"})).json()
        assert aborted["outcome"] == "aborted" and aborted.get("aborted") is True and aborted["login_wait"] is None
        async with pool.acquire() as c:
            assert await c.fetchval("SELECT count(*) FROM nijika_inbox") == 0

        # 3. 再次等待登录并点「登好了，交还继续」：正常唤醒且 trusted_input=True
        async with pool.acquire() as c:
            await nijika_screen.wait_for_login(c, "Example Site", "继续办理")
        assert (await ac.post("/api/nijika/screen/take", json={"viewer_id": vid})).status_code == 200
        done = (await ac.post("/api/nijika/screen/release", json={"viewer_id": vid, "outcome": "logged_in"})).json()
        assert done["outcome"] == "logged_in" and done.get("resumed") is True and done["login_wait"] is None
        async with pool.acquire() as c:
            row = await c.fetchrow("SELECT sender, task_kind, payload FROM nijika_inbox ORDER BY id DESC LIMIT 1")
        assert row is not None and row["sender"] == "owner" and row["task_kind"] == "agent_note"
        payload = json.loads(row["payload"]) if isinstance(row["payload"], str) else row["payload"]
        assert payload["context"]["actor"] == "owner"
        assert payload["context"]["wake"]["trusted_input"] is True


@pytest.mark.asyncio(loop_scope="session")
async def test_picture_channel_refuses_other_sites_and_bad_tickets(monkeypatch):
    async with FakeHermes() as h, ws_app(monkeypatch, h.url) as url:
        h.tickets.add("tk2")
        with pytest.raises(websockets.InvalidStatus):                              # 别的网站的页面：握手就不给
            async with websockets.connect(f"{url}?display_ticket=tk2", origin="https://evil.example"):
                pass
        assert "tk2" in h.tickets                                                   # 票据没被花掉
        for query in ("", "?display_ticket=nope"):                                  # 没票据、票据不对：4401，页面据此重新拿
            async with websockets.connect(f"{url}{query}", origin=ORIGIN) as v:
                with pytest.raises(websockets.ConnectionClosed) as closed:
                    await asyncio.wait_for(v.recv(), 3)
                assert closed.value.rcvd.code == 4401
        async with websockets.connect(f"{url}?display_ticket=tk2", origin=ORIGIN) as v:
            assert await asyncio.wait_for(v.recv(), 3) == b"RFB 003.008\n"
        async with websockets.connect(f"{url}?display_ticket=tk2", origin=ORIGIN) as v:   # 用过的票据再用：不行
            with pytest.raises(websockets.ConnectionClosed) as closed:
                await asyncio.wait_for(v.recv(), 3)
            assert closed.value.rcvd.code == 4401


@pytest.mark.asyncio(loop_scope="session")
async def test_picture_channel_says_screen_gone_when_her_machine_is_unreachable(monkeypatch):
    async with ws_app(monkeypatch, "ws://127.0.0.1:1") as url:
        async with websockets.connect(f"{url}?display_ticket=tk", origin=ORIGIN) as v:
            with pytest.raises(websockets.ConnectionClosed) as closed:
                await asyncio.wait_for(v.recv(), 10)
            assert closed.value.rcvd.code == 4001
