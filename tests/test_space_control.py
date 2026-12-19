"""看图 / 放映厅会话指令：对齐 music_control 的租约、回执、作废语义。"""
import uuid

import pytest

from hakoniwa import space_control


@pytest.mark.asyncio(loop_scope="session")
async def test_space_command_lease_user_takeover_and_surface(pool, clean):
    sid = str(uuid.uuid4())
    async with pool.acquire() as c:
        rid = await c.fetchval("INSERT INTO butler_runs(job,trigger,status) VALUES('ask','owner','running') RETURNING id")
        assert await space_control.heartbeat(c, sid, "owner:test", "gallery", {"revision": 3, "viewing": True}, True) == []
        cid = await space_control.enqueue(c, sid, rid, "next", {}, 3)
        with pytest.raises(ValueError, match="已提交"):
            await space_control.enqueue(c, sid, rid, "next", {}, 3)
        rows = await space_control.heartbeat(c, sid, "owner:test", "gallery", {"revision": 3}, True)
        assert rows[0]["id"] == cid and rows[0]["action"] == "next"
        assert await space_control.heartbeat(c, sid, "owner:test", "gallery", {"revision": 4}, True) == []
        assert await c.fetchval("SELECT status FROM space_commands WHERE id=$1", cid) == "superseded"
        with pytest.raises(ValueError, match="姿态不对|不属于"):
            await space_control.heartbeat(c, sid, "owner:test", "cinema", {"revision": 4}, True)
        with pytest.raises(ValueError, match="已改变"):
            await space_control.enqueue(c, sid, rid, "next", {}, 3)
        await space_control.heartbeat(c, sid, "owner:test", "gallery", {"revision": 4}, False)
        with pytest.raises(ValueError, match="停止"):
            await space_control.enqueue(c, sid, rid, "next", {}, 4)


@pytest.mark.asyncio(loop_scope="session")
async def test_space_receipt_not_success_until_browser_confirms(pool, clean):
    sid = str(uuid.uuid4())
    async with pool.acquire() as c:
        rid = await c.fetchval("INSERT INTO butler_runs(job,trigger,status) VALUES('ask','owner','running') RETURNING id")
        await space_control.heartbeat(c, sid, "owner:test", "cinema", {"revision": 0, "playing": True}, True)
        cid = await space_control.enqueue(c, sid, rid, "pause", {}, 0)
        assert await c.fetchval("SELECT status FROM space_commands WHERE id=$1", cid) == "pending"
        assert not await space_control.acknowledge(c, sid, "owner:other", cid, {"status": "applied"})
        assert await space_control.acknowledge(c, sid, "owner:test", cid, {"status": "failed", "reason": "blocked"})
        assert not await space_control.acknowledge(c, sid, "owner:test", cid, {"status": "applied"})
        assert await c.fetchval("SELECT status FROM space_commands WHERE id=$1", cid) == "failed"


@pytest.mark.asyncio(loop_scope="session")
async def test_space_push_queues_for_live_session(pool, clean):
    sid = str(uuid.uuid4())
    async with pool.acquire() as c:
        await space_control.heartbeat(
            c, sid, "owner:test", "gallery",
            {"revision": 0, "viewing": True, "index": 2, "item_id": "pixiv:1"}, True,
        )
        pushed = await space_control.push(c, "gallery", "next", {}, owner="owner:test")
        assert pushed["queued"] is True and pushed["command"]
        rows = await space_control.heartbeat(c, sid, "owner:test", "gallery", {"revision": 0}, True)
        assert rows[0]["action"] == "next"
        assert await space_control.acknowledge(
            c, sid, "owner:test", rows[0]["id"], {"status": "applied", "revision": 1},
        )


@pytest.mark.asyncio(loop_scope="session")
async def test_space_action_must_match_surface(pool, clean):
    gal = str(uuid.uuid4())
    cin = str(uuid.uuid4())
    async with pool.acquire() as c:
        rid = await c.fetchval("INSERT INTO butler_runs(job,trigger,status) VALUES('ask','owner','running') RETURNING id")
        await space_control.heartbeat(c, gal, "owner:test", "gallery", {"revision": 0}, True)
        with pytest.raises(ValueError, match="不支持"):
            await space_control.enqueue(c, gal, rid, "pause", {}, 0)
        with pytest.raises(ValueError, match="姿态不对"):
            await space_control.heartbeat(c, gal, "owner:test", "cinema", {"revision": 0}, True)
        await space_control.heartbeat(c, cin, "owner:test", "cinema", {"revision": 0, "playing": True}, True)
        with pytest.raises(ValueError, match="不支持"):
            await space_control.enqueue(c, cin, rid, "fav", {}, 0)
        cid = await space_control.enqueue(c, cin, rid, "pause", {}, 0)
        assert cid > 0
        # seek / 字幕 / 音轨也在放映厅约定里（网页与 Mac mpv 接执行体）；各用新 run，避免「本轮已提交」
        for action, args in (
            ("seek", {"seconds": 12}),
            ("cycle_sub", {}),
            ("cycle_audio", {}),
        ):
            rid2 = await c.fetchval(
                "INSERT INTO butler_runs(job,trigger,status) VALUES('ask','owner','running') RETURNING id"
            )
            assert await space_control.enqueue(c, cin, rid2, action, args, 0) > 0


@pytest.mark.asyncio(loop_scope="session")
async def test_space_push_miss_opens_page_when_no_session(pool, clean, monkeypatch):
    """没开看图页时操纵：不装成功，但会广播切页 + miss（ref）。"""
    from hakoniwa import control_park
    control_park.clear_all()
    events = []
    monkeypatch.setattr(
        "hakoniwa.streams.publish_space_event",
        lambda et, payload=None: events.append((et, payload or {})),
    )
    async with pool.acquire() as c:
        out = await space_control.push(c, "gallery", "next", {}, owner="owner:test")
    assert out["queued"] is False and out.get("opened") is True and out.get("parked") is True
    kinds = [e[0] for e in events]
    assert "space_action" in kinds and "space_control_miss" in kinds
    nav = next(p for et, p in events if et == "space_action")
    assert nav.get("op") == "navigate" and nav.get("posture") == "gallery"
    assert nav.get("reason") == "control_miss"
    miss = next(p for et, p in events if et == "space_control_miss")
    assert miss.get("reason") == "no_session" and miss.get("surface") == "gallery"
    assert control_park.peek(owner="owner:test", surface="gallery")["action"] == "next"


@pytest.mark.asyncio(loop_scope="session")
async def test_space_parked_command_delivers_on_heartbeat(pool, clean, monkeypatch):
    """miss 寄存后：页面心跳一到就自动送出，不用她再发一次（ref）。"""
    from hakoniwa import control_park
    control_park.clear_all()
    monkeypatch.setattr("hakoniwa.streams.publish_space_event", lambda *a, **k: None)
    sid = str(__import__("uuid").uuid4())
    async with pool.acquire() as c:
        out = await space_control.push(c, "gallery", "fav", {"on": True}, owner="owner:test")
        assert out.get("parked") is True
        rows = await space_control.heartbeat(
            c, sid, "owner:test", "gallery",
            {"revision": 0, "viewing": True}, True,
        )
    assert len(rows) == 1 and rows[0]["action"] == "fav"
    assert control_park.peek(owner="owner:test", surface="gallery") is None


@pytest.mark.asyncio(loop_scope="session")
async def test_space_push_miss_when_control_disabled(pool, clean, monkeypatch):
    """会话活着但关了动手：不装成功，广播 disabled miss（ref）。"""
    events = []
    monkeypatch.setattr(
        "hakoniwa.streams.publish_space_event",
        lambda et, payload=None: events.append((et, payload or {})),
    )
    sid = __import__("uuid").uuid4()
    sid = str(sid)
    async with pool.acquire() as c:
        await space_control.heartbeat(
            c, sid, "owner:test", "cinema",
            {"revision": 0, "playing": True}, False,
        )
        out = await space_control.push(c, "cinema", "pause", {}, owner="owner:test")
    assert out["queued"] is False and out.get("session") == sid
    assert any(et == "space_control_miss" and p.get("reason") == "disabled" for et, p in events)
    assert not any(et == "space_action" for et, p in events)
