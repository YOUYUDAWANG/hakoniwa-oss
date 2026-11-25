"""全景图：给用户本人看的一页现状图（GET /panorama，2026-11-22）。

箱庭由什么组成、东西怎么流动、跑在哪台机器上、现在什么状况、哪些是他亲口定的。
用户 2026-11-22：「我觉得就都用网页来展示就可以 也不需要重量级工具」，所以是一个不依赖任何工具的单文件网页。

- 页面在 hakoniwa/data/panorama.html，内容集中在文件开头的 DATA 那一段；架构变了改那一段，每块标明是当天现场核对的还是来自记录。
- 不放 static/：那里不用登录就能取，这页写着机器、备份和他的原话，只给本人登录看。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from starlette.requests import Request
from starlette.responses import HTMLResponse, Response
from starlette.routing import Route

from . import http_core

PAGE = Path(__file__).resolve().parent / "data" / "panorama.html"


async def page(request: Request, who: Any) -> Response:
    return HTMLResponse(PAGE.read_text(encoding="utf-8"), headers=http_core.NO_CACHE)


def routes() -> list[Route]:
    return [Route("/panorama", http_core.api("read", owner_only=True)(page), methods=["GET"])]
