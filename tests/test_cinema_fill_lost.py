"""Synthetic container stdout, real parser, ASGI and isolated PG. No process is launched."""
import asyncio
import json
from types import SimpleNamespace

import pytest

from hakoniwa import cinema_media
from hakoniwa.auth import create_key
from test_plain_chat import Gateway, chat_clean, running


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("reply,refused", [
    (b"", False), (b'{"ok":"false"}', False), (b"not-json", False),
    (b'{"ok":false,"error":"no source"}', True),
    (b'{"ok":false,"error":"no recognized result","tried":[{"pick":1,"ok":false}]}', False),
])
async def test_lost_fill_receipt_is_not_a_refusal(pool, settings, chat_clean, monkeypatch, reply, refused):
    saves = []

    class FakeProcess:
        returncode = 0

        async def communicate(self, body):
            payload = json.loads(body)
            if payload["op"] == "library_audit":
                return json.dumps({"ok": True, "missing_episodes": [
                    {"title": "纸船", "season": 1, "tmdb_id": 11, "missing_episodes": [2, 3, 5, 7, 9]}]}).encode(), b""
            assert payload["op"] == "save_source"
            saves.append(payload["title"])
            if len(saves) == 2:
                return reply, b""
            return b'{"ok":true,"pick":1,"duplicate":false,"tried":[]}', b""

    async def fake_process(*args, **kwargs):
        assert args[-2:] == ("synthetic", "cinema-media")
        return FakeProcess()

    monkeypatch.setattr(cinema_media, "asyncio", SimpleNamespace(
        create_subprocess_exec=fake_process, subprocess=asyncio.subprocess, wait_for=asyncio.wait_for))
    async with running(settings.model_copy(update={"cinema_media_ssh": "synthetic"}), monkeypatch, Gateway()) as ac:
        async with pool.acquire() as conn:
            key = await create_key(conn, "cinema-fixture", ["read", "nijika", "sealed"])
            headers = {"Accept": "application/json, text/event-stream", "Authorization": "Bearer " + key}
            params = {"name": "hakoniwa_nijika_cinema",
                      "arguments": {"op": "fill_missing", "title": "纸船", "limit": 4}}
            async with cinema_media.claim_fill_targets(conn, "owner", [(11, 5)]):
                resp = await ac.post("/mcp", headers=headers,
                                     json={"jsonrpc": "2.0", "method": "tools/call", "id": 1, "params": params})
            assert resp.status_code == 200
            result = resp.json()["result"]["structuredContent"]
            recorded = await conn.fetch("SELECT title,status FROM cinema_media_jobs ORDER BY id")

    assert not result["ok"] and not result["verified"]
    assert result["local_busy"] == [{"title": "纸船 第5集"}]
    assert not result["duplicates"] and result["submitted"][0]["title"] == "纸船 第2集"
    if refused:
        assert saves == ["纸船 第2集", "纸船 第3集", "纸船 第7集"]
        assert [r["status"] for r in recorded] == ["submitted", "failed", "submitted"]
        assert result["failed"][0]["title"] == "纸船 第3集" and len(result["submitted"]) == 2
        assert not result.get("unconfirmed") and not result.get("not_attempted")
    else:
        assert saves == ["纸船 第2集", "纸船 第3集"]
        assert [(r["title"], r["status"]) for r in recorded] == [("纸船 第2集", "submitted")]
        assert result["unconfirmed"] == {"title": "纸船 第3集"} and not result["failed"]
        assert result["not_attempted"] == [{"title": "纸船 第7集"}]


@pytest.mark.parametrize("reply", [
    None, [], {}, {"error": "unavailable"}, {"ok": 0}, {"ok": 1}, {"ok": "false"},
    {"duplicate": "true"}, {"ok": False, "duplicate": True}, {"ok": True, "error": "unavailable"},
    {"ok": True, "pick": "bad"}, {"ok": True, "duplicate": False, "already_in_115": True},
])
def test_ambiguous_receipts_are_not_a_result(reply):
    assert not cinema_media.confirmed_save_receipt(reply)


@pytest.mark.parametrize("reply", [
    {"ok": False, "error": "no candidate"}, {"ok": False, "message": "declined", "pick": 1},
    {"ok": True, "pick": 2, "duplicate": False, "kind": "share", "tried": []},
    {"ok": True, "pick": 1, "duplicate": True, "already_in_115": True}, {"duplicate": True},
])
def test_confirmed_reply_includes_definite_refusal_and_duplicate(reply):
    assert cinema_media.confirmed_save_receipt(reply)
