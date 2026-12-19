"""A write request may reach the media service even when its reply is malformed."""
import pytest

from hakoniwa import mcp_tools, server
from test_cinema import client, emby_acl  # noqa: F401

from test_nijika_cinema_media import _ctx, _state, _who


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("answer, unknown", [
    ({}, True), ({"ok": "false"}, True),
    ({"ok": False, "error": "提交回包异常", "tried": [{"pick": 1, "ok": False}]}, True),
    ({"ok": False, "error": "此来源已撤下"}, False),
    ({"ok": True, "title": "钟楼纸鸢", "message": "已接手"}, False),
])
async def test_quick_save_distinguishes_unconfirmed_and_rejected(client, pool, settings, monkeypatch, answer, unknown):
    calls = []

    async def media(op, payload):
        assert op == "save_source"
        calls.append(payload)
        return answer

    monkeypatch.setattr(server.state, "cinema_media_transport", media, raising=False)
    before = mcp_tools._state
    try:
        web = client.post("/api/cinema/media/save", json={"title": "钟楼纸鸢 网页", "pick": 1}, headers=client.h)
        assert web.status_code < 500 or web.status_code == 502
        mcp_tools.bind(_state(pool, settings, media))
        chat = await mcp_tools.hakoniwa_nijika_cinema("save", _ctx(_who()), title="钟楼纸鸢 主聊", pick=1)
    finally:
        mcp_tools.bind(before)
    assert [call["title"] for call in calls] == ["钟楼纸鸢 网页", "钟楼纸鸢 主聊"]
    shown = web.json()
    async with pool.acquire() as conn:
        statuses = await conn.fetch("SELECT status FROM cinema_media_jobs WHERE title LIKE '钟楼纸鸢%' ORDER BY id")
    if unknown:
        assert shown.get("status") == chat.get("status") == "unconfirmed"
        assert shown["ok"] is chat["ok"] is False
        assert "先核对状态" in shown["error"] and "先核对状态" in chat["error"]
        assert not statuses
    elif answer["ok"]:
        assert shown["status"] == chat["status"] == "submitted"
        assert [row["status"] for row in statuses] == ["submitted", "submitted"]
    else:
        assert shown["ok"] is chat["ok"] is False
        assert shown["error"] == chat["message"] == "此来源已撤下"
        assert [row["status"] for row in statuses] == ["failed"]
