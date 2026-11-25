"""助手的屏幕：把 Hermes 自带的 Bot Screen 接进箱庭（2026-11-15，年轮 、）。

用户 2026-11-15：「他们如果有成熟的做法的话 就抄他们成熟的做法 不要自己造轮子」。所以这里只做转发，不重写任何一层：

- 屏幕本身、她的浏览器和电脑操作开在哪、接管时挡住她的操作（控制租约和 RFB 输入闸门）、一次性票据，
  全是 Hermes 的（她机器上 `hermes dashboard`，只听本机 9119；经专用隧道到 cloud_server 的 127.0.0.1:19119）。
- 这里做三件事：把 `display.*` 几个方法包成只有本人能调的接口；把画面的 WebSocket 原样转过去；
  接管和交还记审计。
- 画面通道不自己认人：能连上的前提是拿到 Hermes 的一次性票据（30 秒、用一次就废），票据只能从
  只有本人能调的 `observe` 接口拿到。另外核对 Origin，别的网站的页面连不进来。
- 状态照后端规范第 1 条：带采样时间；没配、连不上、屏幕没开，各自照实说，不回落成看起来正常的值。
- viewer_id 是 Hermes 按连接发的：这里对 Hermes 只保持一条 JSON-RPC 连接，断了重连以后旧的 viewer_id 作废，
  接口回 410 viewer_mismatch，页面重新 observe 一次就好
  （409 留给「Hermes 照实拒绝了」，比如屏幕没开）。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote

import websockets
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import BaseRoute, Route, WebSocketRoute
from starlette.websockets import WebSocket, WebSocketDisconnect

log = logging.getLogger(__name__)

CONNECT_TIMEOUT = 6.0     # 连她那边的接口最多等这么久
RPC_TIMEOUT = 15.0        # 一次调用最多等这么久（display.start 要起 Xvnc 和桌面，几秒）
WS_PATH = "/api/nijika/screen/ws"
CLOSE_BAD_TICKET = 4401   # 和 Hermes 的关闭码一致：页面据此重新 observe
CLOSE_SCREEN_GONE = 4001
CLOSE_NOT_ALLOWED = 4403


class ScreenError(Exception):
    """Hermes 那边照实拒绝了（屏幕没开、viewer_id 不是这条连接发的……）。"""

    def __init__(self, message: str, code: str = "") -> None:
        super().__init__(message)
        self.code = code


class ScreenUnreachable(Exception):
    """连不上她机器上的屏幕接口（她的电脑关了、隧道断了、服务没起）。"""


def _srv() -> Any:
    from . import http_core
    return http_core


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def viewer_hash(viewer_id: str) -> str:
    """Hermes 广播租约时只给持有者 viewer_id 的 sha256 前 12 位（原值是凭据，不外传）。"""
    return hashlib.sha256(viewer_id.encode()).hexdigest()[:12]


class ScreenLink:
    """到 Hermes `/api/ws` 的一条 JSON-RPC 连接：用到时才连，断了下次再连。"""

    def __init__(self, url: str, token: str) -> None:
        self.url, self.token = url.rstrip("/"), token
        self._ws: Any = None
        self._reader: asyncio.Task[None] | None = None
        self._pending: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self._next_id = 0
        self._lock = asyncio.Lock()

    @property
    def configured(self) -> bool:
        return bool(self.url and self.token)

    async def _open(self) -> None:
        self._ws = await websockets.connect(f"{self.url}/api/ws?token={quote(self.token, safe='')}",
                                            max_size=None, open_timeout=CONNECT_TIMEOUT)
        self._reader = asyncio.create_task(self._read(self._ws))

    async def _read(self, ws: Any) -> None:
        """一直读：按 id 把结果交给等的人；事件（租约变了之类）读掉不用，页面自己按间隔取状态。"""
        try:
            async for raw in ws:
                try:
                    msg = json.loads(raw)
                except (TypeError, ValueError):
                    continue
                fut = self._pending.pop(msg.get("id"), None) if isinstance(msg, dict) else None
                if fut is not None and not fut.done():
                    fut.set_result(msg)
        except (OSError, websockets.WebSocketException):
            pass
        finally:
            for fut in self._pending.values():
                if not fut.done():
                    fut.set_exception(ScreenUnreachable("到助手屏幕接口的连接断了"))
            self._pending.clear()
            if self._ws is ws:
                self._ws = None

    async def close(self) -> None:
        ws, self._ws = self._ws, None
        if ws is not None:
            try:
                await ws.close()
            except (OSError, websockets.WebSocketException):
                pass
        if self._reader is not None:
            self._reader.cancel()
            self._reader = None

    async def call(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        if not self.configured:
            raise ScreenUnreachable("没有配置助手的屏幕接口")
        async with self._lock:
            try:
                if self._ws is None:
                    await self._open()
                self._next_id += 1
                rid = self._next_id
                fut: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
                self._pending[rid] = fut
                await self._ws.send(json.dumps({"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}}))
                msg = await asyncio.wait_for(fut, RPC_TIMEOUT)
            except ScreenUnreachable:
                raise
            except (OSError, websockets.WebSocketException, asyncio.TimeoutError) as exc:
                await self.close()
                raise ScreenUnreachable(f"连不上助手的屏幕接口（{type(exc).__name__}）") from exc
        if msg.get("error"):
            err = msg["error"]
            raise ScreenError(str(err.get("message") or "屏幕接口拒绝了"), str((err.get("data") or {}).get("code") or ""))
        return msg.get("result") or {}


_link: ScreenLink | None = None


def link() -> ScreenLink:
    """全进程一条。设置变了（测试里换地址）就换一条新的。"""
    global _link
    s = _srv().state.settings
    url, token = s.nijika_screen_url, s.nijika_screen_token.get_secret_value()
    if _link is None or (_link.url, _link.token) != (url.rstrip("/"), token):
        _link = ScreenLink(url, token)
    return _link


def _public(st: dict[str, Any], viewer_id: str = "") -> dict[str, Any]:
    """Hermes 的状态里只挑页面要的；socket 路径、进程号、内存这些不给页面。"""
    lease = st.get("lease") or {}
    return {
        "configured": True, "reachable": True, "sampled_at": _now(),
        "installed": bool(st.get("installed")), "running": bool(st.get("running")),
        "geometry": st.get("geometry"), "blocker": st.get("blocker"),
        "has_browser": bool(st.get("browser")),
        "lease": {"holder": lease.get("holder") or "agent", "since": lease.get("since"),
                  "mine": bool(viewer_id) and lease.get("holder") == "human" and lease.get("viewer_hash") == viewer_hash(viewer_id)},
    }


def _fail(exc: Exception) -> Response:
    srv = _srv()
    if isinstance(exc, ScreenError):
        if exc.code == "viewer_mismatch":
            return srv._json(410, {"error": "viewer_mismatch", "detail": "这个查看身份已经作废，重新打开屏幕"})
        return srv._json(409, {"error": "screen", "detail": str(exc)})
    return srv._json(502, {"error": "screen_unreachable", "detail": str(exc)})


async def api_status(request: Request, who: Any) -> Response:
    """屏幕现在什么样：没配、连不上、没开、谁在控制。连不上不算接口出错，照实返回 reachable=false。"""
    srv = _srv()
    lk = link()
    lw = None
    try:
        async with srv.state.pool.acquire() as conn:
            lw = await pending_login_wait(conn)
    except Exception:  # noqa: BLE001
        lw = None
    if not lk.configured:
        return srv._json(200, {"configured": False, "reachable": False, "sampled_at": _now(), "detail": "没有配置助手的屏幕接口", "login_wait": lw})
    try:
        st = await lk.call("display.status")
    except (ScreenUnreachable, ScreenError) as exc:
        return srv._json(200, {"configured": True, "reachable": False, "sampled_at": _now(), "detail": str(exc), "login_wait": lw})
    return srv._json(200, {**_public(st, request.query_params.get("viewer_id", "")), "login_wait": lw})


async def api_thumbnail(request: Request, who: Any) -> Response:
    """一张缩略图。有人接管时 Hermes 不给（画面里可能有正在输入的东西），照它的原因返回。"""
    try:
        out = await link().call("display.thumbnail")
    except (ScreenUnreachable, ScreenError) as exc:
        return _fail(exc)
    return _srv()._json(200, {"data_url": out.get("data_url"), "suppressed": out.get("suppressed"), "sampled_at": _now()})


async def api_start(request: Request, who: Any) -> Response:
    srv = _srv()
    try:
        st = await link().call("display.start")
    except (ScreenUnreachable, ScreenError) as exc:
        await srv.audit(who, "nijika_screen_start", {}, {"error": str(exc)}, ok=False)
        return _fail(exc)
    await srv.audit(who, "nijika_screen_start", {}, {"running": bool(st.get("running"))})
    return srv._json(200, _public(st))


async def api_observe(request: Request, who: Any) -> Response:
    """拿一张连画面用的一次性票据，和这次查看的身份（viewer_id，接管、交还时带上）。"""
    srv = _srv()
    body = await srv._body(request)
    try:
        out = await link().call("display.observe", {"viewer_id": str(body.get("viewer_id") or "")})
    except (ScreenUnreachable, ScreenError) as exc:
        return _fail(exc)
    vid = str(out.get("viewer_id") or "")
    lw = None
    try:
        async with srv.state.pool.acquire() as conn:
            lw = await pending_login_wait(conn)
    except Exception:  # noqa: BLE001
        lw = None
    return srv._json(200, {**_public(out, vid), "ticket": out.get("ticket"), "viewer_id": vid, "ws_path": WS_PATH, "login_wait": lw})


async def api_take(request: Request, who: Any) -> Response:
    """接管：之后键盘鼠标归这个查看者，她的电脑操作和浏览器工具被 Hermes 挡住，直到交还。"""
    srv = _srv()
    vid = str((await srv._body(request)).get("viewer_id") or "")
    if not vid:
        raise ValueError("要带 viewer_id")
    try:
        out = await link().call("display.lease.acquire", {"viewer_id": vid, "reason": "箱庭里接管"})
    except (ScreenUnreachable, ScreenError) as exc:
        await srv.audit(who, "nijika_screen_take", {}, {"error": str(exc)}, ok=False)
        return _fail(exc)
    await srv.audit(who, "nijika_screen_take", {}, {"holder": (out.get("lease") or {}).get("holder")})
    lw = None
    try:
        async with srv.state.pool.acquire() as conn:
            lw = await pending_login_wait(conn)
    except Exception:  # noqa: BLE001
        lw = None
    return srv._json(200, {"lease": _public({"lease": out.get("lease")}, vid)["lease"], "login_wait": lw})


# 她碰到要他登录的网站（计划阶段 4.4）：他在卡上点「去她的屏幕登录」时记一笔（settings 的 screen.login_wait），
# 2026-11-23 语义化改造：区分三种交还意图（outcome）：
# - logged_in（显式点「登好了，交还继续」或旧调用缺省）：清除 login_wait 并唤醒她继续；
# - aborted（点「登不了，先取消」）：清除 login_wait，绝不唤醒后台；
# - leave（切页/关标签页自动释放租约）：仅释放控制权，保留 login_wait，绝不误发「他登好了」。
LOGIN_WAIT_KEY = "screen.login_wait"
LOGIN_WAIT_HOURS = 3
RELEASE_OUTCOMES = frozenset({"logged_in", "aborted", "leave"})


async def wait_for_login(conn: Any, site: str, resume: str) -> None:
    value = json.dumps({"site": site, "resume": resume, "at": _now()}, ensure_ascii=False)
    await conn.execute("""INSERT INTO settings(key, value, updated_by) VALUES ($1, $2, 'owner')
                          ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()""", LOGIN_WAIT_KEY, value)


async def pending_login_wait(conn: Any) -> dict[str, Any] | None:
    """读取仍在有效期内的登录协助状态（供前端决定是否展示「登好了 / 登不了」双按钮）。"""
    raw = await conn.fetchval(
        f"SELECT value FROM settings WHERE key = $1 AND updated_at > now() - interval '{LOGIN_WAIT_HOURS} hours'",
        LOGIN_WAIT_KEY,
    )
    if not raw:
        await conn.execute(
            f"DELETE FROM settings WHERE key = $1 AND updated_at <= now() - interval '{LOGIN_WAIT_HOURS} hours'",
            LOGIN_WAIT_KEY,
        )
        return None
    try:
        w = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(w, dict):
        return None
    return {"site": str(w.get("site") or ""), "at": str(w.get("at") or "")}


async def clear_login_wait(conn: Any) -> bool:
    """显式取消等待中的登录协助（不唤醒后台）。"""
    deleted = await conn.fetchval("DELETE FROM settings WHERE key = $1 RETURNING key", LOGIN_WAIT_KEY)
    return bool(deleted)


async def resume_after_login(conn: Any, sealer: Any) -> int | None:
    """交还时调：有等着的登录就交给她接着做，返回任务编号；没有返回 None。"""
    from . import nijika_bridge
    raw = await conn.fetchval(
        f"DELETE FROM settings WHERE key = $1 AND updated_at > now() - interval '{LOGIN_WAIT_HOURS} hours' RETURNING value", LOGIN_WAIT_KEY)
    await conn.execute("DELETE FROM settings WHERE key = $1", LOGIN_WAIT_KEY)   # 过期的也清掉
    if not raw:
        return None
    w = json.loads(raw)
    prompt = (f"【他登好了】他在你的屏幕上登录了 {w.get('site', '')}，已经把屏幕交还给你。\n"
              f"接着做：{w.get('resume', '')}\n登录状态在你的浏览器里，直接用；还是登不进去就告诉他卡在哪。")
    return await nijika_bridge.enqueue_task(
        conn,
        sealer,
        task_kind="agent_note",
        prompt=prompt,
        sender="owner",
        job="agent_note",
        context={
            "sender": "owner",
            "actor": "owner",
            "signal_kind": "screen_login_resume",
            "login_site": w.get("site", ""),
        },
    )


async def api_release(request: Request, who: Any) -> Response:
    """交还给她。支持 outcome：logged_in（登好了继续）/ aborted（登不了取消）/ leave（仅切页离开，不误触发已登录）。"""
    srv = _srv()
    body = await srv._body(request)
    vid = str(body.get("viewer_id") or "")
    outcome = str(body.get("outcome") or "logged_in").strip().lower()
    if outcome not in RELEASE_OUTCOMES:
        outcome = "leave"
    params: dict[str, Any] = {"viewer_id": vid} if vid and not body.get("force") else {"force": True}
    try:
        out = await link().call("display.lease.release", params)
    except (ScreenUnreachable, ScreenError) as exc:
        await srv.audit(who, "nijika_screen_release", {"force": "force" in params, "outcome": outcome}, {"error": str(exc)}, ok=False)
        return _fail(exc)
    await srv.audit(
        who,
        "nijika_screen_release",
        {"force": "force" in params, "outcome": outcome},
        {"holder": (out.get("lease") or {}).get("holder")},
    )
    resumed = None
    aborted = False
    lw = None
    try:
        async with srv.state.pool.acquire() as conn:
            if outcome == "logged_in":
                resumed = await resume_after_login(conn, srv.state.sealer)
            elif outcome == "aborted":
                aborted = await clear_login_wait(conn)
            else:
                lw = await pending_login_wait(conn)
    except Exception:  # noqa: BLE001  叫她接着做没成不影响交还本身
        log.warning("交还以后处理登录状态没成", exc_info=True)
    return srv._json(
        200,
        {
            "lease": _public({"lease": out.get("lease")}, vid)["lease"],
            "outcome": outcome,
            "login_wait": lw,
            **({"resumed": True} if resumed else {}),
            **({"aborted": True} if aborted else {}),
        },
    )


async def ws_screen(ws: WebSocket) -> None:
    """画面：浏览器里的 noVNC <-> Hermes 的 `/api/display/ws`，字节原样转。输入能不能到她的屏幕由 Hermes 按租约判。"""
    s = _srv().state.settings
    if ws.headers.get("origin") != s.origin:
        await ws.close(code=CLOSE_NOT_ALLOWED)
        return
    await ws.accept()
    ticket = ws.query_params.get("display_ticket", "")
    if not ticket or not s.nijika_screen_url:
        await ws.close(code=CLOSE_BAD_TICKET, reason="no ticket")
        return
    try:
        up = await websockets.connect(f"{s.nijika_screen_url.rstrip('/')}/api/display/ws?display_ticket={quote(ticket, safe='')}",
                                      max_size=None, open_timeout=CONNECT_TIMEOUT)
    except (OSError, websockets.WebSocketException, asyncio.TimeoutError):
        await ws.close(code=CLOSE_SCREEN_GONE, reason="screen unreachable")
        return

    # 浏览器这头是怎么断的。只有明确的 1000/1001 才照样告诉 Hermes（它据此把控制权交还给她）。
    # noVNC 断开时不带关闭码，这里看到的是 1005，而连接直接掉了（合上电脑、断网）看到的也是 1005，分不出来：
    # 一律当掉线，不交还——人可能正登录到一半，她不能接着动。所以页面离开时要自己调 release 明说交还（screen-view.js 的 stop）。
    client_code = 1006

    async def down() -> None:
        async for chunk in up:
            if isinstance(chunk, bytes):
                await ws.send_bytes(chunk)

    async def upward() -> None:
        nonlocal client_code
        while True:
            msg = await ws.receive()
            if msg["type"] == "websocket.disconnect":
                client_code = int(msg.get("code") or 1006)
                return
            data = msg.get("bytes")
            if data is not None:
                await up.send(data)

    tasks = [asyncio.create_task(down()), asyncio.create_task(upward())]
    done: set[asyncio.Task[None]] = set()
    try:
        done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for t in pending:
            t.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        for t in done:
            exc = t.exception()
            if exc and not isinstance(exc, (WebSocketDisconnect, OSError, websockets.WebSocketException)):
                log.warning("nijika screen ws ended: %r", exc)
    finally:
        if tasks[1] in done:   # 浏览器先断：把它的关闭码带给 Hermes
            try:
                await up.close(code=client_code if client_code in (1000, 1001) else 1011)
            except (OSError, websockets.WebSocketException):
                pass
        else:                   # Hermes 先断（票据不对、屏幕关了、被别的查看者接管）：关闭码带给页面
            try:
                await ws.close(code=up.close_code or 1011, reason=(up.close_reason or "")[:100])
            except RuntimeError:
                pass


def routes() -> list[BaseRoute]:
    """全部只有本人能用：key 再大也不行（看她的屏幕、动她的键盘鼠标）。"""
    guard = _srv().api("sealed", owner_only=True)
    return [
        Route("/api/nijika/screen", guard(api_status), methods=["GET"]),
        Route("/api/nijika/screen/thumbnail", guard(api_thumbnail), methods=["GET"]),
        Route("/api/nijika/screen/start", guard(api_start), methods=["POST"]),
        Route("/api/nijika/screen/observe", guard(api_observe), methods=["POST"]),
        Route("/api/nijika/screen/take", guard(api_take), methods=["POST"]),
        Route("/api/nijika/screen/release", guard(api_release), methods=["POST"]),
        WebSocketRoute(WS_PATH, ws_screen),
    ]
