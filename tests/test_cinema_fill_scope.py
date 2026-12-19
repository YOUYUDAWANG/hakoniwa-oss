"""Cinema maintenance must not turn extra constraints into an unfiltered write."""
import pytest

from hakoniwa import server
from hakoniwa.auth import create_key
from test_plain_chat import Gateway, chat_clean, running


@pytest.mark.asyncio(loop_scope="session")
async def test_unknown_episode_scope_is_not_dropped_by_mcp(pool, settings, chat_clean, monkeypatch):
    calls = []

    async def media(op, payload):
        calls.append(op)
        if op == "library_audit":
            return {"ok": True, "missing_episodes": [
                {"title": "纸船", "season": 1, "tmdb_id": 11, "missing_episodes": [2, 3]}]}
        assert op == "save_source"
        return {"ok": True}

    async with running(settings, monkeypatch, Gateway()) as ac:
        monkeypatch.setattr(server.state, "cinema_media_transport", media, raising=False)
        async with pool.acquire() as conn:
            key = await create_key(conn, "cinema-fixture", ["read", "nijika", "sealed"])
        headers = {"Accept": "application/json, text/event-stream", "Authorization": "Bearer " + key}

        async def rpc(**args):
            params = {"name": "hakoniwa_nijika_cinema", "arguments": {"title": "纸船", **args}}
            resp = await ac.post("/mcp", headers=headers,
                                 json={"jsonrpc": "2.0", "method": "tools/call", "id": 1, "params": params})
            assert resp.status_code == 200
            return resp.json()["result"]

        for op, action, scope in (("maintain", "fill_missing", {"episodes": [3]}),
                                  ("curate", "missing_fill", {"episode_numbers": [3]}),
                                  (" FILL_MISSING ", "", {"extra_condition": "fixture-private"})):
            result = await rpc(op=op, action=action, **scope)
            assert result["isError"] and "未提交" in str(result) and "fixture-private" not in str(result)
        assert not calls
        result = await rpc(op="maintain", action="fill_missing", season=0, item_id="", year="", tmdb_id=11)
        assert len(result["structuredContent"]["submitted"]) == 2 and calls.count("save_source") == 2
