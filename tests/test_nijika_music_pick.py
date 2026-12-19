"""虹夏在对话里挑歌，要排进正在开着的播放器，默认成为真正的下一首。

以前 op=pick 只把 JSON 交回虹夏。预期「下一首给我安排类似的歌」，切下一首放出来的仍是旧队列里的《7 Senses》。
"""

from __future__ import annotations

import re
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from starlette.requests import Request

from hakoniwa import mcp_tools, music, music_control, music_picks, server
from hakoniwa.auth import Principal
from hakoniwa.seal import Sealer


def _apply_append(queue, index, args):
    """与 music-engine.js 的 append_picks 同一条规则，用来核对心跳送出去的命令。"""
    have = {s["id"] for s in queue}
    added = []
    for song in args["songs"]:
        if song["id"] in have:
            continue
        have.add(song["id"])
        added.append({**song, "by": "nijika"})
        if len(added) >= 20:
            break
    at = index + 1 if args.get("next") else len(queue)
    return queue[:at] + added + queue[at:]


def _picked(*ids, extra=None):
    songs = []
    for sid in ids:
        songs.append({
            "id": sid, "title": f"《{sid}》", "artist": "甲", "album": "乙", "albumId": "al-1",
            "duration": 180, "why": "像刚才那首", "nope": "不要带给播放器", **(extra or {}),
        })
    return songs


class _Library:
    async def play_counts(self):
        return [], []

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
        return music.Conf(url="http://music.test", user="demo_user", password="secret-not-logged")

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


def _who(kind="key", name="nijika"):
    scopes = frozenset({"nijika"}) if kind == "key" else frozenset()
    return Principal(kind=kind, name=name, scopes=scopes)


async def _call(st, who, **kwargs):
    prev = mcp_tools._state
    mcp_tools.bind(st)
    try:
        return await mcp_tools.hakoniwa_nijika_music("pick", _ctx(who), **kwargs)
    finally:
        mcp_tools.bind(prev)


async def _open(conn, sid, owner, revision=3, song=True, enabled=True):
    snap = {"revision": revision, "status": "playing", "position": 12, "duration": 200, "volume": 0.8, "repeat": "off"}
    if song:
        snap["song"] = {"id": "now", "title": "正在放", "artist": "甲", "album": "乙"}
    await music_control.heartbeat(conn, sid, owner, snap, enabled)


@pytest.mark.skipif(shutil.which("node") is None, reason="要本机的 node")
def test_engine_puts_picked_songs_immediately_next():
    r = subprocess.run(["node", str(Path(__file__).parent / "test_music_engine.mjs")], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0 and "pick inserts as next" in r.stdout, r.stdout + r.stderr
    session = Path("hakoniwa/static/views/music-session.js").read_text(encoding="utf-8")
    # 只认这个判断在不在，不认空格（2026-11-16 a001f22e 重排过这一行，旧断言按无空格的写法一直红着）
    assert re.search(r"c\.action\s*===\s*'append_picks'", session)


@pytest.mark.asyncio(loop_scope="session")
async def test_pick_inserts_the_new_song_as_next_ahead_of_the_old_queue(pool, clean, settings, picked):
    """活跃会话里正在放歌时，op=pick 把这批插到当前这首后面。下一首变成新歌，旧的《7 Senses》被挤到后面。
    用户暂停（版本号加一）之后，这条指令还在，播放器心跳仍能取到。"""
    sid = "11111111-1111-4111-8111-111111111111"
    older = "22222222-2222-4222-8222-222222222222"
    picked["songs"] = _picked("pick1", "pick2", "bad id", "pick1")
    st = _state(pool, settings)
    async with pool.acquire() as conn:
        await _open(conn, older, "owner:listener", revision=1)
        await conn.execute("UPDATE music_sessions SET updated_at = now() - interval '5 seconds' WHERE id=$1", older)
        await _open(conn, sid, "owner:listener", revision=3)
    out = await _call(st, _who(), direction="像刚才那首")
    assert out["ok"] is True and out["queued"] is True and out["position"] == "next"
    assert out["session"] == sid and out["song_ids"] == ["pick1", "pick2"]
    assert out["offer"]["line"] == "接着听这几首"
    assert "secret-not-logged" not in str(out)
    async with pool.acquire() as conn:
        row = await conn.fetchrow("SELECT run_id, action, args, expected_revision, status FROM music_commands WHERE id=$1", out["command"])
        assert row["run_id"] is None and row["action"] == "append_picks" and row["status"] == "pending"
        assert row["expected_revision"] == 3 and row["args"]["next"] is True
        assert [s["id"] for s in row["args"]["songs"]] == ["pick1", "pick2"]
        assert row["args"]["songs"][0]["why"] == "像刚才那首" and "nope" not in row["args"]["songs"][0]
        assert "secret-not-logged" not in str(row["args"])
        # 用户按了暂停，版本号从 3 变成 4：普通控制指令会作废，这批「下一首」还在
        commands = await music_control.heartbeat(conn, sid, "owner:listener", {
            "revision": 4, "status": "paused", "song": {"id": "now", "title": "正在放", "artist": "甲"},
        }, True)
    assert len(commands) == 1 and commands[0]["id"] == out["command"]
    queue = [{"id": "now", "title": "正在放"}, {"id": "7senses", "title": "7 Senses"}, {"id": "old", "title": "更后面"}]
    queued = _apply_append(queue, 0, commands[0]["args"])
    upcoming = queued[1:]
    assert upcoming[0]["id"] == "pick1" and upcoming[0]["by"] == "nijika"
    assert [s["id"] for s in upcoming[:3]] == ["pick1", "pick2", "7senses"]


@pytest.mark.asyncio(loop_scope="session")
async def test_pick_tail_and_no_live_player_do_not_pretend_the_song_was_queued(pool, clean, settings, picked):
    sid = "33333333-3333-4333-8333-333333333333"
    st = _state(pool, settings)
    who = _who()
    # 没开播放器：歌挑出来了，但不能说已经排上
    missed = await _call(st, who)
    assert missed["ok"] is True and missed["queued"] is False and missed["command"] is None
    assert missed["songs"][0]["id"] == "pick1"
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM music_commands") == 0
        await _open(conn, sid, "owner:listener", song=False)
    # 播放器在线且允许接管、只是暂未放歌：允许排进队列待播（不再无故报 no_playback）
    idle = await _call(st, who)
    assert idle["queued"] is True and idle["command"] is not None
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM music_commands") == 1
        await conn.execute("DELETE FROM music_commands")
        await conn.execute("UPDATE music_sessions SET updated_at = now() - interval '30 seconds' WHERE id=$1", sid)
        await _open(conn, sid, "owner:listener")
        await conn.execute("UPDATE music_sessions SET updated_at = now() - interval '30 seconds' WHERE id=$1", sid)
    stale = await _call(st, who)
    assert stale["queued"] is False
    async with pool.acquire() as conn:
        await _open(conn, sid, "owner:listener", enabled=False)
    off = await _call(st, who)
    assert off["queued"] is False
    # 别的主人的播放器，本人的调用碰不到
    async with pool.acquire() as conn:
        await _open(conn, sid, "owner:listener")
    other = await _call(st, _who(kind="owner", name="someone-else"))
    assert other["queued"] is False
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM music_commands") == 0
        await conn.execute(
            "INSERT INTO settings(key, value, updated_by) VALUES ('music.autocontinue', 'off', 'test')")
    closed = await _call(st, who)
    assert closed["ok"] is False and "关闭" in closed["error"]
    picked["songs"] = _picked("tail1", "tail2")
    async with pool.acquire() as conn:
        await conn.execute("DELETE FROM settings WHERE key='music.autocontinue'")
        await _open(conn, sid, "owner:listener", revision=8)
    tail = await _call(st, who, position="tail")
    assert tail["queued"] is True and tail["position"] == "tail" and tail["song_ids"] == ["tail1", "tail2"]
    async with pool.acquire() as conn:
        args = await conn.fetchval("SELECT args FROM music_commands WHERE id=$1", tail["command"])
    assert args["next"] is False
    queue = _apply_append(
        [{"id": "now"}, {"id": "7senses"}, {"id": "old"}], 0, args)
    assert [s["id"] for s in queue] == ["now", "7senses", "old", "tail1", "tail2"]
    bad = await _call(st, who, position="middle")
    assert bad["ok"] is False and "position" in bad["error"]
    # 再挑一批：还没送达的上一批作废，心跳只拿到最新的，下一首是新的第一首
    picked["songs"] = _picked("new1", "new2")
    again = await _call(st, who)
    assert again["queued"] is True and again["song_ids"] == ["new1", "new2"]
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT status FROM music_commands WHERE id=$1", tail["command"]) == "superseded"
        commands = await music_control.heartbeat(conn, sid, "owner:listener", {
            "revision": 8, "status": "playing", "song": {"id": "now", "title": "正在放"},
        }, True)
    assert len(commands) == 1 and commands[0]["args"]["next"] is True
    nxt = _apply_append([{"id": "now"}, {"id": "7senses"}], 0, commands[0]["args"])
    assert nxt[1]["id"] == "new1"
    # 超过 60 秒还没被播放器取走：这批作废，不一直占着「下一首」
    async with pool.acquire() as conn:
        await conn.execute("UPDATE music_commands SET created_at = now() - interval '65 seconds' WHERE id=$1", again["command"])
        assert await music_control.heartbeat(conn, sid, "owner:listener", {
            "revision": 8, "status": "playing", "song": {"id": "now", "title": "正在放"},
        }, True) == []
        assert await conn.fetchval("SELECT status FROM music_commands WHERE id=$1", again["command"]) == "superseded"


@pytest.mark.asyncio(loop_scope="session")
async def test_a_pending_pause_is_delivered_before_the_picked_songs(pool, clean, settings, picked):
    """挑歌和暂停同时挂着时，按入队顺序逐条送到播放器（Wave B 改为按 id FIFO 顺序派发）。"""
    sid = "44444444-4444-4444-8444-444444444444"
    st = _state(pool, settings)
    picked["songs"] = _picked("pick1")
    async with pool.acquire() as conn:
        await _open(conn, sid, "owner:listener", revision=3)
        rid = await conn.fetchval("INSERT INTO butler_runs(job, trigger, status) VALUES ('ask', 'owner', 'running') RETURNING id")
    picked_out = await _call(st, _who())
    pick_id = picked_out["command"]
    async with pool.acquire() as conn:
        pause_id = await music_control.enqueue(conn, sid, rid, "pause", {}, 3)
        first = await music_control.heartbeat(conn, sid, "owner:listener", {
            "revision": 3, "status": "playing", "song": {"id": "now", "title": "正在放"},
        }, True)
        assert [c["id"] for c in first] == [pick_id] and first[0]["action"] == "append_picks" and first[0]["args"]["next"] is True
        queued = _apply_append([{"id": "now"}, {"id": "7senses"}], 0, first[0]["args"])
        assert queued[1]["id"] == "pick1"
        assert await music_control.acknowledge(conn, sid, "owner:listener", pick_id, {"status": "applied", "playback_status": "playing", "revision": 3})
        second = await music_control.heartbeat(conn, sid, "owner:listener", {
            "revision": 3, "status": "playing", "song": {"id": "now", "title": "正在放"},
        }, True)
    assert [c["id"] for c in second] == [pause_id] and second[0]["action"] == "pause"


@pytest.mark.asyncio(loop_scope="session")
async def test_pick_logs_one_nijika_batch_and_stamps_it_on_songs_for_the_player_and_the_report(pool, clean, settings, picked):
    """她在对话里排的这一批记成 nijika 来处；批次号跟着歌交给虹夏和播放器，网页放完报回来时带同一个号。"""
    from hakoniwa import music_recs
    sid = "11111111-1111-4111-8111-111111111111"
    picked["songs"] = _picked("pick1", "pick2")
    st = _state(pool, settings)
    async with pool.acquire() as conn:
        await _open(conn, sid, "owner:listener", revision=3)
    out = await _call(st, _who(), direction="像刚才那首")
    assert out["ok"] is True
    async with pool.acquire() as conn:
        rows = await conn.fetch("SELECT owner, batch, song_id, surface, station, slot FROM music_rec_picks ORDER BY id")
        cmd = await conn.fetchrow("SELECT args FROM music_commands WHERE id=$1", out["command"])
    assert [(r["batch"], r["song_id"], r["surface"], r["station"], r["slot"]) for r in rows] == [
        (rows[0]["batch"], "pick1", "nijika", "", 1), (rows[0]["batch"], "pick2", "nijika", "", 2)]
    batch = rows[0]["batch"]
    assert [(s["id"], s["recBatch"], s["recSurface"]) for s in out["songs"]] == [("pick1", batch, "nijika"), ("pick2", batch, "nijika")]
    assert [(s["id"], s["recBatch"], s["recSurface"]) for s in cmd["args"]["songs"]] == [("pick1", batch, "nijika"), ("pick2", batch, "nijika")]
    async with pool.acquire() as conn:      # 挑选记录记在调用方（虹夏的钥匙）名下，和原来一样
        assert await music_recs.surface_stats(conn, rows[0]["owner"], days=30) == {
            "nijika": {"picked": 2, "generated": 2, "presented": 0, "chosen": 0, "batches": 1, "played": 0, "finished": 0, "skipped": 0}}
