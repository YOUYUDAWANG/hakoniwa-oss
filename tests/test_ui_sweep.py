"""桌面形态带真数据点一遍，不许有页面报错（2026-11-09 回归）。

在「今天」点约定的「做到了」每次都报 onFlush is not a function，一直没被发现：原有无头测试
（verify_os_headless.js）的假后端对所有接口只回空数据，走不到有数据才会跑的代码。这里用测试库起一个真服务、
灌几条目标、约定、人、流水，再让 tests/ui_sweep.mjs 把每个 app 的标签、详情、展开类按钮和「做到了」点一遍。"""

from __future__ import annotations

import asyncio
import json
import shutil
import socket
from datetime import date, timedelta
from pathlib import Path

import httpx
import pytest
import uvicorn

from fakes import FakeNenrin
from hakoniwa import domains, server
from hakoniwa.seal import Sealer

SWEEP = Path(__file__).parent / "space_sweep.mjs"
from browser_env import HAVE_BROWSER, needs_browser


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def _seed(pool, sealer: Sealer) -> None:
    P = domains.COLLECTIONS
    today = date.today()
    async with pool.acquire() as c:
        hua = await domains.create(c, P["people"], {"name": "示例联系人", "relation": "伙伴", "every_days": 14}, sealer, "t", "web")
        await domains.create(c, P["promises"], {"person_id": hua["id"], "direction": "我答应的", "what": "把报价单发给示例联系人",
                                                 "due": (today + timedelta(days=2)).isoformat()}, sealer, "t", "web")
        await domains.create(c, P["interactions"], {"person_id": hua["id"], "on_date": today.isoformat(), "summary": "吃饭聊了新店"}, sealer, "t", "web")
        g = await domains.create(c, P["goals"], {"title": "N1 一次过", "area": "学习", "progress": 40,
                                                  "target_date": (today + timedelta(days=30)).isoformat()}, sealer, "t", "web")
        await domains.create(c, P["goal_logs"], {"goal_id": g["id"], "on_date": today.isoformat(), "note": "做了一套模拟"}, sealer, "t", "web")
        await domains.create(c, P["transactions"], {"on_date": today.isoformat(), "direction": "支出", "amount": 980, "currency": "JPY",
                                                     "category": "餐饮", "merchant": "松屋"}, sealer, "t", "web")
        await domains.create(c, P["life_events"], {"on_date": today.isoformat(), "title": "煤炉店开张", "kind": "里程碑"}, sealer, "t", "web")


@needs_browser
@pytest.mark.asyncio(loop_scope="session")
async def test_desktop_apps_click_through_without_page_errors(pool, clean, settings, monkeypatch):
    fake = FakeNenrin()
    real = server.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    port = _free_port()
    s = settings.model_copy(update={"dev_owner": True, "host": "127.0.0.1", "port": port})
    await _seed(pool, Sealer(s.seal_key.get_secret_value()))
    srv = uvicorn.Server(server.uvicorn_config(server.build_app(s), s, grace=1))

    async def serve():
        # uvicorn 启动失败（端口被占、启动钩子出错）会直接 sys.exit(3)，在同一进程里会把整个 pytest 带走、不留报错
        # （2026-11-09 全量测试三次以退出码 3 无声中断）。接住它，变成本条测试失败并带上原因。
        try:
            await srv.serve()
        except SystemExit as exc:
            raise AssertionError(f"测试服务没起来（uvicorn 退出码 {exc.code}）") from exc
    task = asyncio.create_task(serve())
    try:
        for _ in range(200):
            if srv.started or task.done():
                break
            await asyncio.sleep(0.05)
        if task.done():
            task.result()   # 把启动失败的原因抛出来
        assert srv.started
        proc = await asyncio.create_subprocess_exec("node", str(SWEEP), f"http://127.0.0.1:{port}",
                                                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        out, err = await asyncio.wait_for(proc.communicate(), timeout=150)
        assert proc.returncode == 0, err.decode()[-1500:]
        res = json.loads(out.decode().strip().splitlines()[-1])
    finally:
        srv.should_exit = True
        if not task.done():
            await asyncio.wait_for(task, timeout=10)
    cov = res["coverage"]
    assert cov["postures"] == 9 and cov["settings"] is True, cov
    assert res["errors"] == [], "\n".join(res["errors"])
