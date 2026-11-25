"""全景图（/panorama）只给本人登录看：页面写着机器、备份和他的原话，不能像 static/ 那样不登录就取到。"""

from __future__ import annotations

import pytest
from starlette.testclient import TestClient

from hakoniwa import server


@pytest.mark.asyncio(loop_scope="session")
async def test_panorama_is_served_to_the_owner_only(pool, clean, settings):
    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True})), client=("127.0.0.1", 5000)) as tc:
        r = tc.get("/panorama")
        assert r.status_code == 200, r.text
        assert r.headers["content-type"].startswith("text/html")
        assert "箱庭全景图" in r.text and "const DATA" in r.text
    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": False})), client=("127.0.0.1", 5000)) as tc:
        assert tc.get("/panorama").status_code == 401
        assert tc.get("/static/../data/panorama.html").status_code in (401, 404)
