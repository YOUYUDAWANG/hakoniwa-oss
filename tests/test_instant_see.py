"""说了马上看见（2026-11-16）：壁纸 SSE、自留地 MCP 广播、音乐 control、stage goto。"""

from __future__ import annotations

import io
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image
from starlette.requests import Request

from hakoniwa import living_desk, mcp_tools, music_control, sanctuary, space_wallpaper, streams
from hakoniwa.auth import Principal
from hakoniwa.seal import Sealer

ROOT = Path(__file__).resolve().parents[1]
SHELL = ROOT / "hakoniwa" / "static" / "space" / "space-shell.js"
PICKER = ROOT / "hakoniwa" / "static" / "space" / "wallpaper-picker.js"


def _png(color=(40, 80, 120)) -> bytes:
    im = Image.new("RGB", (8, 8), color)
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def _ctx(who: Principal):
    scope = {
        "type": "http", "http_version": "1.1", "method": "POST", "scheme": "http", "path": "/mcp",
        "raw_path": b"/mcp", "query_string": b"", "headers": [], "client": ("127.0.0.1", 5000),
        "server": ("test", 80), "state": {"principal": who},
    }
    return SimpleNamespace(request_context=SimpleNamespace(request=Request(scope)))


def _sealer(settings) -> Sealer:
    return Sealer(settings.seal_key.get_secret_value())


def test_shell_listens_for_wallpaper_and_space_action():
    text = SHELL.read_text(encoding="utf-8")
    assert "wallpaper_patch" in text
    assert "space_action" in text
    assert "clearDismissed" in text
    assert "已切换至${pageName}" in text
    assert "clearDismissed" in PICKER.read_text(encoding="utf-8")


@pytest.mark.asyncio(loop_scope="session")
async def test_put_image_publishes_wallpaper_patch(pool, clean):
    streams.clear_space_events()
    async with pool.acquire() as conn:
        out = await space_wallpaper.put_image(conn, _png(), actor="key:nijika")
    assert out["ok"] is True
    recent = streams.recent_space_events(limit=10)
    assert any(ev["event"] == "wallpaper_patch" and ev["data"].get("present") for ev in recent)


@pytest.mark.asyncio(loop_scope="session")
async def test_sanctuary_mcp_create_publishes_resource_changed(pool, clean, settings):
    streams.clear_space_events()
    async with pool.acquire() as conn:
        out = await sanctuary.handle_mcp_sanctuary_op(
            conn, _sealer(settings), "create",
            slug="instant-see-gift",
            kind="mini_tool",
            title="即时礼物",
            code_html="<html><body>hi</body></html>",
            nijika_words="给你",
        )
    assert out["ok"] is True
    recent = streams.recent_space_events(limit=10)
    hit = [ev for ev in recent if ev["event"] == "resource_changed" and ev["data"].get("collection") == "sanctuary"]
    assert hit, "MCP create 必须广播 resource_changed"
    assert hit[-1]["data"].get("slug") == "instant-see-gift"


def test_resolve_goto_posture_aliases():
    assert living_desk.resolve_goto_posture("听歌")["posture"] == "music"
    assert living_desk.resolve_goto_posture("看图")["posture"] == "gallery"
    assert living_desk.resolve_goto_posture("ask")["posture"] == "talk"
    assert living_desk.resolve_goto_posture("mercari")["posture"] == "economy"
    with pytest.raises(ValueError):
        living_desk.resolve_goto_posture("不是一页")


@pytest.mark.asyncio(loop_scope="session")
async def test_stage_goto_publishes_space_action(pool, clean, settings):
    streams.clear_space_events()
    st = SimpleNamespace(pool=pool, settings=settings, sealer=_sealer(settings))
    out = await living_desk.nijika_stage_goto(st, posture="music", wait_s=0)
    assert out["pushed"] is True
    assert out["target"]["posture"] == "music"
    recent = streams.recent_space_events(limit=10)
    assert any(
        ev["event"] == "space_action"
        and ev["data"].get("op") == "navigate"
        and ev["data"].get("posture") == "music"
        for ev in recent
    )


@pytest.mark.asyncio(loop_scope="session")
async def test_stage_goto_carries_safe_date_and_slug(pool, clean, settings):
    """goto 可带日历日期 / 自留地 slug，非法日期丢掉、slug 只留安全字符。"""
    streams.clear_space_events()
    st = SimpleNamespace(pool=pool, settings=settings, sealer=_sealer(settings))
    await living_desk.nijika_stage_goto(
        st, posture="calendar", date="2027-01-02", slug="gift/../x", wait_s=0,
    )
    nav = next(
        ev["data"] for ev in streams.recent_space_events(limit=10)
        if ev["event"] == "space_action" and ev["data"].get("posture") == "calendar"
    )
    assert nav.get("date") == "2027-01-02"
    assert nav.get("slug") == "gift..x"
    streams.clear_space_events()
    await living_desk.nijika_stage_goto(st, posture="sanctuary", date="明天", slug="ok-slug", wait_s=0)
    nav2 = next(
        ev["data"] for ev in streams.recent_space_events(limit=10)
        if ev["event"] == "space_action" and ev["data"].get("posture") == "sanctuary"
    )
    assert "date" not in nav2
    assert nav2.get("slug") == "ok-slug"


@pytest.mark.asyncio(loop_scope="session")
async def test_music_push_control_queues_when_session_live(pool, clean):
    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO music_sessions(id, owner, revision, enabled, snapshot, updated_at)
               VALUES ('11111111-1111-4111-8111-111111111111', 'owner:dev', 3, true,
                       '{"revision":3,"status":"playing","song":{"id":"s1","title":"A"}}'::jsonb, now())"""
        )
        pushed = await music_control.push_control(conn, "pause", owner="owner:dev")
    assert pushed["queued"] is True
    assert pushed["action"] == "pause"
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT action, status FROM music_commands WHERE id=$1", pushed["command"]
        )
    assert row["action"] == "pause" and row["status"] == "pending"


@pytest.mark.asyncio(loop_scope="session")
async def test_music_push_control_disabled_or_missing(pool, clean):
    async with pool.acquire() as conn:
        missing = await music_control.push_control(conn, "next")
        assert missing["queued"] is False
        await conn.execute(
            """INSERT INTO music_sessions(id, owner, revision, enabled, snapshot, updated_at)
               VALUES ('22222222-2222-4222-8222-222222222222', 'owner:dev', 1, false,
                       '{"revision":1}'::jsonb, now())"""
        )
        blocked = await music_control.push_control(conn, "next", owner="owner:dev")
    assert blocked["queued"] is False
    assert "关了" in blocked["note"]


@pytest.mark.asyncio(loop_scope="session")
async def test_music_push_picks_miss_opens_page(pool, clean, monkeypatch):
    """排歌没命中：不装成功，但打开听歌并广播 miss；成功时广播 music_picks（）。"""
    from hakoniwa import control_park
    control_park.clear_all()
    events = []
    monkeypatch.setattr(
        "hakoniwa.streams.publish_space_event",
        lambda et, payload=None: events.append((et, payload or {})),
    )
    songs = [{"id": "p1", "title": "甲"}, {"id": "p2", "title": "乙"}]
    async with pool.acquire() as conn:
        missing = await music_control.push_picks(conn, songs, owner="owner:dev")
        assert missing["queued"] is False and missing.get("opened") is True and missing.get("parked") is True
        assert any(et == "space_action" and p.get("posture") == "music" for et, p in events)
        assert any(
            et == "space_control_miss" and p.get("reason") == "no_session" and p.get("action") == "append_picks"
            for et, p in events
        )
        assert control_park.peek(owner="owner:dev", surface="music")["action"] == "append_picks"

        events.clear()
        await conn.execute(
            """INSERT INTO music_sessions(id, owner, revision, enabled, snapshot, updated_at)
               VALUES ('44444444-4444-4444-8444-444444444444', 'owner:dev', 1, false,
                       '{"revision":1,"song":{"id":"s1"}}'::jsonb, now())"""
        )
        blocked = await music_control.push_picks(conn, songs, owner="owner:dev")
        assert blocked["queued"] is False and "关了" in blocked["note"]
        assert any(et == "space_control_miss" and p.get("reason") == "disabled" for et, p in events)
        assert not any(et == "space_action" for et, p in events)

        events.clear()
        await conn.execute(
            """UPDATE music_sessions SET enabled=true,
                   snapshot='{"revision":1,"status":"idle"}'::jsonb, updated_at=now()
               WHERE id='44444444-4444-4444-8444-444444444444'"""
        )
        idle = await music_control.push_picks(conn, songs, owner="owner:dev")
        assert idle["queued"] is False and idle.get("opened") is True
        assert any(et == "space_control_miss" and p.get("reason") == "no_playback" for et, p in events)
        assert any(et == "space_action" and p.get("posture") == "music" for et, p in events)

        events.clear()
        await conn.execute(
            """UPDATE music_sessions SET
                   snapshot='{"revision":2,"status":"playing","song":{"id":"s1","title":"A"}}'::jsonb,
                   revision=2, updated_at=now()
               WHERE id='44444444-4444-4444-8444-444444444444'"""
        )
        ok = await music_control.push_picks(conn, songs, owner="owner:dev")
        assert ok["queued"] is True and ok["command"]
        assert any(et == "music_picks" and p.get("count") == 2 for et, p in events)


@pytest.mark.asyncio(loop_scope="session")
async def test_music_parked_control_delivers_on_heartbeat(pool, clean, monkeypatch):
    """听歌 miss 寄存后：心跳一到自动送出（）。"""
    import uuid
    from hakoniwa import control_park
    control_park.clear_all()
    monkeypatch.setattr("hakoniwa.streams.publish_space_event", lambda *a, **k: None)
    sid = str(uuid.uuid4())
    async with pool.acquire() as conn:
        out = await music_control.push_control(conn, "pause", owner="owner:dev")
        assert out.get("parked") is True
        rows = await music_control.heartbeat(
            conn, sid, "owner:dev",
            {"revision": 0, "status": "playing", "song": {"id": "s1", "title": "A"}},
            True,
        )
    assert len(rows) == 1 and rows[0]["action"] == "pause"
    assert control_park.peek(owner="owner:dev", surface="music") is None


@pytest.mark.asyncio(loop_scope="session")
async def test_mcp_music_control_and_stage_goto(pool, clean, settings, monkeypatch):
    who = Principal("key", "nijika-instant", frozenset({"nijika", "write", "sealed"}))
    st = SimpleNamespace(
        pool=pool, settings=settings, sealer=_sealer(settings),
        brain=SimpleNamespace(now_fn=lambda: datetime.now(timezone.utc)),
    )
    mcp_tools.bind(st)
    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO music_sessions(id, owner, revision, enabled, snapshot, updated_at)
               VALUES ('33333333-3333-4333-8333-333333333333', 'owner:dev', 2, true,
                       '{"revision":2,"status":"playing","song":{"id":"s2","title":"B"}}'::jsonb, now())"""
        )

    async def _owner(_conn, _who):
        return "owner:dev"

    monkeypatch.setattr("hakoniwa.nijika_mcp._resolve_music_owner", _owner)
    out = await mcp_tools.hakoniwa_nijika_music("control", _ctx(who), action="pause")
    assert out["ok"] is True and out["queued"] is True

    streams.clear_space_events()
    goto = await mcp_tools.hakoniwa_nijika_stage("goto", _ctx(who), posture="gallery")
    assert goto["ok"] is True and goto["pushed"] is True
    assert goto["target"]["posture"] == "gallery"
