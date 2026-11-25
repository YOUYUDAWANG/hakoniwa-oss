"""点名一首却走「挑一批」：不能静默排进另外几首并回成功，也不改成只排这一首。"""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from starlette.requests import Request

from hakoniwa import mcp_tools, music, music_control, music_picks, server
from hakoniwa.auth import Principal
from hakoniwa.seal import Sealer


def _picked(*ids):
    return [{
        "id": sid, "title": f"《{sid}》", "artist": "甲", "album": "乙", "albumId": "al-1",
        "duration": 180, "why": "像刚才那首",
    } for sid in ids]


class _Library:
    async def play_counts(self):
        return [], []

    async def call(self, method: str, **params):
        if method == "getSong":
            sid = params.get("id") or "the-one"
            return {"song": {"id": sid, "title": "点名的那首", "artist": "示例乐队", "album": "示例乐队", "duration": 200}}
        return {}

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


def _ctx(who: Principal):
    scope = {
        "type": "http", "http_version": "1.1", "method": "POST", "scheme": "http", "path": "/mcp",
        "raw_path": b"/mcp", "query_string": b"", "headers": [], "client": ("127.0.0.1", 5000),
        "server": ("test", 80), "state": {"principal": who},
    }
    return SimpleNamespace(request_context=SimpleNamespace(request=Request(scope)))


@pytest.fixture
def picked(monkeypatch):
    box = {"songs": _picked("pick1", "pick2"), "calls": 0}

    async def propose(*_a, **_k):
        box["calls"] += 1
        return {"songs": box["songs"], "offer": {"line": "接着听这几首"}}

    async def conf():
        return music.Conf(url="http://music.test", user="chaoyi", password="secret-not-logged")

    monkeypatch.setattr(server, "_music_conf", conf)
    monkeypatch.setattr(server, "_music_client", lambda _c: _Library())
    monkeypatch.setattr(music_picks, "propose", propose)
    return box


def _state(pool, settings):
    async def config():
        return None

    return SimpleNamespace(
        pool=pool,
        sealer=Sealer(settings.seal_key.get_secret_value()),
        settings=settings,
        brain=SimpleNamespace(now_fn=lambda: datetime.now(timezone.utc), config=config),
        llm_transport=None,
    )


def _who():
    return Principal(kind="key", name="nijika", scopes=frozenset({"nijika"}))


async def _call(st, who, **kwargs):
    prev = mcp_tools._state
    mcp_tools.bind(st)
    try:
        return await mcp_tools.hakoniwa_nijika_music("pick", _ctx(who), **kwargs)
    finally:
        mcp_tools.bind(prev)


async def _open(conn, sid, owner):
    snap = {
        "revision": 3, "status": "playing", "position": 12, "duration": 200, "volume": 0.8, "repeat": "off",
        "song": {"id": "now", "title": "正在放", "artist": "甲", "album": "乙"},
    }
    await music_control.heartbeat(conn, sid, owner, snap, True)


@pytest.mark.asyncio(loop_scope="session")
async def test_pick_refuses_a_named_song_instead_of_queueing_five_others(pool, clean, settings, picked):
    """播放器开着时，挑一批若带了指定的那一首，必须拒绝并用人话指路。
    不能去挑另外几首，不能回成功，审计也不能记成指定了某一首。没点名时仍按口味挑。"""
    sid = "55555555-5555-4555-8555-555555555555"
    st = _state(pool, settings)
    who = _who()
    async with pool.acquire() as conn:
        await _open(conn, sid, "owner:listener")

    # Wave B：显式带 song_id 时直接顺手走 play_next 排队，不再逼模型多跑一轮
    direct = await _call(st, who, song_id="the-one", direction="像刚才那首")
    assert direct["ok"] is True and direct.get("queued") is True and picked["calls"] == 0
    async with pool.acquire() as conn:
        await conn.execute("DELETE FROM music_commands")

    named = [
        {"title": "青春コンプレックス", "artist": "示例乐队"},
        {"ref": "netease:123"},
        {"q": "群青"},
    ]
    for kwargs in named:
        out = await _call(st, who, **kwargs)
        assert out["ok"] is False, kwargs
        assert out.get("queued") is not True and out.get("songs") in (None, [])
        assert out.get("song_ids") in (None, [])
        err = out["error"]
        assert "song_id" in err and "play_next" in err and "enqueue" in err and "play" in err
        assert "青春" not in err and "群青" not in err and "netease:123" not in err
    assert picked["calls"] == 0, "点了名就不能去挑那另外几首"
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM music_commands") == 0
        rows = await conn.fetch(
            "SELECT params, result, ok FROM audit_log WHERE action='mcp:nijika_music:pick' ORDER BY id")
    assert len(rows) == len(named) + 1 and rows[0]["ok"] is True
    for row in rows[1:]:
        assert row["ok"] is False
        assert "song_id" not in row["params"]
        blob = f"{row['params']} {row['result']}"
        assert "指定了某一首" not in blob
        assert "青春" not in blob and "群青" not in blob and "netease" not in blob

    blank = await _call(st, who, song_id="  \t ", title="  ", ref=" ", q=" ", direction="像刚才那首")
    assert blank["ok"] is True and blank["queued"] is True and blank["song_ids"] == ["pick1", "pick2"]
    assert "secret-not-logged" not in str(blank)
    assert picked["calls"] == 1
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT params, ok FROM audit_log WHERE action='mcp:nijika_music:pick' ORDER BY id DESC LIMIT 1")
        args = await conn.fetchval("SELECT args FROM music_commands WHERE id=$1", blank["command"])
    assert row["ok"] is True and "song_id" not in row["params"]
    assert [s["id"] for s in args["songs"]] == ["pick1", "pick2"]
    assert "the-one" not in str(args)
