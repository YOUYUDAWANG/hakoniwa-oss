"""云端搜索和云端发现在真浏览器里点一遍（2026-11-17）。

起一个接了假 Navidrome 和假在线网关的真服务，让 tests/music_online_sweep.mjs 去点：
搜索先出结果、在线歌曲行歌名独占一行、音源页签只列有结果的且切换不再发请求、
被限流时给「重试」而不是「没有找到」、加载更多的结果并进同曲、首页货架有「全部」能看全。"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import urllib.parse as U
from pathlib import Path

import httpx
import pytest
import uvicorn

from browser_env import needs_browser
from fakes import FakeNenrin
from hakoniwa import music, music_online, nenrin, server
from test_music import PASSWORD, FakeGateway
from test_music_online import FakeOnlineGateway

SWEEP = Path(__file__).parent / "music_online_sweep.mjs"
pytestmark = pytest.mark.filterwarnings("ignore:The HMAC key is")

LONG = "アイドル - 劇場版総集編のための特別に長い長い長いタイトル (Movie Edit) [2026 Remaster]"


def _track(prov: str, sid: str, title: str, artist: str = "YOASOBI", album: str = "THE BOOK 3") -> dict:
    return {"id": f"online:{prov}:{sid}", "provider": prov, "sourceLabel": music_online.PROVIDER_LABELS[prov], "sourceId": sid,
            "title": title, "artist": artist, "album": album, "durationMs": 213000}


class SearchGateway(FakeOnlineGateway):
    """在假网关上加：第一次搜索被限流、两页结果（第二页带同曲的另一个音源）、能翻页的货架。"""

    def __init__(self):
        super().__init__()
        self.throttle_once = True
        self.search_calls = 0

    def handler(self, req: httpx.Request) -> httpx.Response:
        path = req.url.path
        q = dict(U.parse_qsl(req.url.query.decode()))
        if path == "/search":
            self.search_calls += 1
            if self.throttle_once:
                self.throttle_once = False
                return httpx.Response(429, json={"error": "搜索过于频繁，请稍候再试"})
            if int(q.get("offset") or 0) > 0:
                return httpx.Response(200, json={"tracks": [_track("youtube", "yt9", "アイドル"), _track("youtube", "yt2", "夜に駆ける", album="")],
                                                 "nextOffset": None, "total": 7, "warnings": []})
            return httpx.Response(200, json={"tracks": [
                _track("netease", "101", "アイドル"), _track("kuwo", "268650423", "アイドル"), _track("qq", "q1", "アイドル"),
                _track("netease", "102", LONG), _track("qq", "q7", "群青", album="THE BOOK"),
            ], "nextOffset": 30, "total": 7, "warnings": []})
        if path == "/cloud" and q.get("kind") in ("playlists", "new-albums"):
            off = int(q.get("offset") or 0)
            kind = "playlist" if q["kind"] == "playlists" else "album"
            items = [{"id": str(9000 + off + i), "title": f"{'歌单' if kind == 'playlist' else '新碟'} {off + i + 1}", "subtitle": "编辑部", "type": kind} for i in range(30)]
            return httpx.Response(200, json={"items": items, "nextOffset": off + 30 if off < 30 else None})
        return super().handler(req)


@needs_browser
@pytest.mark.asyncio(loop_scope="session")
async def test_online_search_and_cloud_home_in_a_browser(pool, clean, settings, monkeypatch, tmp_path):
    gw, on = FakeGateway(), SearchGateway()
    music._INTERNAL.clear()
    music._INTERNAL.update(at=0.0, value=None)
    music_online._TICKETS.clear()
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    monkeypatch.setattr(server.state, "music_transport", httpx.MockTransport(gw.handler), raising=False)
    monkeypatch.setattr(server.state, "online_transport", httpx.MockTransport(on.handler), raising=False)
    monkeypatch.setattr(server.state, "music_media_transport", httpx.MockTransport(lambda req: httpx.Response(404)), raising=False)
    key_file = tmp_path / "gateway.key"
    key_file.write_text("gw-test-key", encoding="utf-8")
    with socket.socket() as so:
        so.bind(("127.0.0.1", 0))
        port = so.getsockname()[1]
    s = settings.model_copy(update={"dev_owner": True, "host": "127.0.0.1", "port": port, "navidrome_db": "",
                                    "music_online_url": "http://online.test", "music_online_key_file": str(key_file)})
    srv = uvicorn.Server(server.uvicorn_config(server.build_app(s), s, grace=1))
    task = asyncio.create_task(srv.serve())
    try:
        for _ in range(200):
            if srv.started or task.done():
                break
            await asyncio.sleep(0.05)
        assert srv.started
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}") as c:
            r = await c.post("/api/music/config", json={"url": "http://127.0.0.1:4535", "user": "demo_user", "password": PASSWORD}, headers={"Origin": s.origin})
            assert r.status_code == 200, r.text
        shots = [os.environ["MUSIC_ONLINE_SHOTS"]] if os.environ.get("MUSIC_ONLINE_SHOTS") else []
        proc = await asyncio.create_subprocess_exec("node", str(SWEEP), f"http://127.0.0.1:{port}", *shots, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        out, err = await asyncio.wait_for(proc.communicate(), timeout=120)
        assert proc.returncode == 0, err.decode()[-1500:]
    finally:
        srv.should_exit = True
        if not task.done():
            await asyncio.wait_for(task, timeout=10)
    res = json.loads(out.decode().strip().splitlines()[-1])
    assert res["errors"] == [], res["errors"]
    assert res["checks"] and all(res["checks"].values()), {k: v for k, v in res["checks"].items() if not v}
    # 整个过程网关只被搜了四次：被限流的那次、重试的那次、加载更多的那次、手机那一页重新进来搜的那次；
    # 切音源、开关合并、同一个词再搜一遍，一次都没有
    assert on.search_calls == 4, on.search_calls


@needs_browser
@pytest.mark.asyncio(loop_scope="session")
async def test_search_keeps_keyboard_focus_when_online_sources_arrive():
    script = SWEEP.with_name("music_search_focus_during_late_sources.mjs")
    proc = await asyncio.create_subprocess_exec(
        "node", str(script), stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    out, err = await asyncio.wait_for(proc.communicate(), timeout=30)
    assert proc.returncode == 0, (out + err).decode()[-4000:]
