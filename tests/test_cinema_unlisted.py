"""主聊所用影院只读回执：未列出、不可核验、可选项不得相互替代。"""
from datetime import datetime, timezone
from types import SimpleNamespace

import httpx
import pytest

from hakoniwa import mcp_tools
from hakoniwa.auth import Principal
from test_cinema_chat_episode import screening
from test_nijika_cinema_media import _ctx


@pytest.fixture
def lookup(screening, monkeypatch):
    cfg, emby = screening
    async def no_write(*args, **kwargs):
        pass
    monkeypatch.setattr(mcp_tools, "_audit", no_write)
    state = SimpleNamespace(settings=cfg, brain=SimpleNamespace(now_fn=lambda: datetime.now(timezone.utc)))
    monkeypatch.setattr(mcp_tools, "_state", state)
    ctx = _ctx(Principal(kind="owner", name="synthetic", scopes=frozenset()))

    async def call(op, **kwargs):
        return await mcp_tools.hakoniwa_nijika_cinema(op, ctx, title="纸船", **kwargs)
    return state, emby, call


@pytest.mark.parametrize("case", ["not_listed", "empty", "stale", "revoked", "offline", "ambiguous", "no_file"])
async def test_episode_absence_does_not_imply_authority_or_submission(lookup, case):
    state, emby, call = lookup
    listed = False
    def handle(req):
        nonlocal listed
        if listed and case == "revoked" and req.url.params.get("Ids") == "sn2":
            return httpx.Response(200, json={"Items": []})
        res = emby.handler(req)
        if req.url.path.endswith("/Shows/se1/Episodes") and req.url.params.get("SeasonId") == "sn2":
            listed = True
            if case == "offline":
                return httpx.Response(503)
            if case == "empty":
                return httpx.Response(200, json={"Items": []})
            row = res.json()["Items"][0]
            if case == "stale":
                row["ParentIndexNumber"] = 1
            if case == "ambiguous":
                row["IndexNumber"] = 3
                return httpx.Response(200, json={"Items": [row, row]})
            if case == "no_file":
                emby.items_by_id["ep2"].update(IndexNumber=3, MediaSources=[])
                row.update(IndexNumber=3, MediaSources=[])
            return httpx.Response(200, json={"Items": [row]})
        return res
    state.cinema_transport = httpx.MockTransport(handle)
    out = await call("item", season=2, episode=3)
    assert not out["ok"] and "capsule" not in out and all(m == "GET" for m, _, _ in emby.calls)
    if case == "not_listed":
        assert out["reason"] == "episode_not_listed"
        assert out["target"] == {"series_id": "se1", "season_id": "sn2", "season": 2, "episode": 3}
        assert "无法锁定季号" in out["error"] and "没有提交" in out["error"]
    else:
        assert "target" not in out and out.get("reason") != "episode_not_listed"


@pytest.mark.parametrize("response", [
    {"found": 0, "candidates": [], "hint": "pick then save"},
    {"found": 1, "candidates": []}, {"found": 0}, {"candidates": []},
    {"found": 0, "candidates": [], "partial": True},
    {"found": 0, "candidates": [], "ok": False},
    {"found": 0, "candidates": [], "query": "纸船续篇"},
])
async def test_empty_search_does_not_invite_submission(lookup, response):
    state, emby, call = lookup
    async def fake(op, payload):
        assert op == "find_sources"
        return response
    state.cinema_media_transport = fake
    out = await call("search")
    if response.get("hint"):
        assert out["ok"] and out["found"] == 0 and "暂未返回" in out["hint"]
        assert "save" not in out["hint"] and "subscribe" not in out["hint"]
    else:
        assert not out["ok"] and "found" not in out
