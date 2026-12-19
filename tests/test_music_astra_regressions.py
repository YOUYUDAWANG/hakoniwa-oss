"""针对 2026-12-01 Codex Astra 全量后端审查确认缺陷的精准回归测试。"""

from __future__ import annotations

import asyncio
import io
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from hakoniwa import atelier, music, music_control, music_feedback, music_history, music_online, music_remux, music_song_art_v2


def _make_png(w: int, h: int) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (w, h), (30, 40, 60)).save(buf, format="PNG")
    return buf.getvalue()


def test_stale_song_art_delete_does_not_unbind_other_songs_or_delete_image() -> None:
    deleted_queries: list[str] = []

    class FakeConn:
        async def fetchrow(self, sql: str, *args: Any) -> Any:
            return {
                "id": 99,
                "version_id": 10,
                "work_id": 5,
                "author": "song_art",
                "blob_key": "",
                "thumb_blob_key": "",
                "gallery_media_id": None,
            }

        async def fetch(self, sql: str, *args: Any) -> list[dict[str, Any]]:
            if "atelier_work_id = $1" in sql:
                return [{"song_id": "song-A", "variant": "song-auto"}]
            return [{"song_id": "song-B", "variant": "bound-99"}]

        async def execute(self, sql: str, *args: Any) -> None:
            deleted_queries.append(sql)

    out = asyncio.run(music_song_art_v2.delete_song_art_image(None, FakeConn(), 99, song_id="song-C-stale"))  # type: ignore[arg-type]
    assert out["ok"] is True
    assert out["deleted"] is False
    assert out.get("already_gone") is True
    assert deleted_queries == []


def test_library_snapshot_hides_private_playlists_when_user_missing(tmp_path: Path) -> None:
    db_path = tmp_path / "nd.db"
    with sqlite3.connect(db_path) as db:
        db.executescript(
            """
            CREATE TABLE user (id TEXT, user_name TEXT);
            INSERT INTO user VALUES ('u1', 'alice');
            CREATE TABLE media_file (id TEXT, title TEXT, artist TEXT, album TEXT, album_id TEXT, artist_id TEXT, duration REAL);
            INSERT INTO media_file VALUES ('s1', 'Song 1', 'Art', 'Alb', 'al1', 'ar1', 180);
            CREATE TABLE playlist (id TEXT, name TEXT, owner_id TEXT, public INTEGER, comment TEXT, duration REAL, song_count INTEGER);
            INSERT INTO playlist VALUES ('p-priv', 'Alice Secret', 'u1', 0, '', 180, 1);
            INSERT INTO playlist VALUES ('p-pub', 'Public Mix', 'u1', 1, '', 180, 1);
            CREATE TABLE playlist_tracks (id INTEGER, playlist_id TEXT, media_file_id TEXT);
            INSERT INTO playlist_tracks VALUES (1, 'p-priv', 's1'), (2, 'p-pub', 's1');
            """
        )
    res = music.catalog_snapshot(str(db_path), "unknown-user")
    assert res is not None
    _, snap = res
    names = [p["name"] for p in snap["playlists"]]
    assert names == ["Public Mix"]


def test_add_to_playlist_raises_on_subsonic_failed_status() -> None:
    class FakeResp:
        def __init__(self, payload: dict[str, Any]) -> None:
            self._payload = payload

        def json(self) -> dict[str, Any]:
            return self._payload

    class FakeHTTP:
        async def get(self, path: str, params: Any = None) -> FakeResp:
            if path == "/rest/updatePlaylist":
                return FakeResp({"subsonic-response": {"status": "failed", "error": {"message": "denied"}}})
            return FakeResp({"subsonic-response": {"status": "ok"}})

    client = music.Client(music.Conf(url="http://nd.local", user="u", password="p"))
    client.http = FakeHTTP()  # type: ignore[assignment]

    async def fake_call(name: str, **kw: Any) -> dict[str, Any]:
        if name == "getPlaylists":
            return {"playlists": {"playlist": [{"id": "pl-1", "name": "虹夏带来的"}]}}
        if name == "getPlaylist":
            return {"playlist": {"id": "pl-1", "entry": []}}
        return {}

    client.call = fake_call  # type: ignore[method-assign]
    with pytest.raises(music.MusicError, match="denied"):
        asyncio.run(client.add_to_playlist("虹夏带来的", ["s1"]))


def test_fit_narrow_portrait_crops_2_3_and_preserves_native_9_195() -> None:
    native = _make_png(852, 1846)
    assert atelier._fit_narrow_portrait("852x1846", native) == native  # noqa: SLF001

    wide_portrait = _make_png(1024, 1536)
    fitted = atelier._fit_narrow_portrait("852x1846", wide_portrait)  # noqa: SLF001
    with Image.open(io.BytesIO(fitted)) as im:
        w, h = im.size
    assert h == 1536
    assert abs((w / h) - (852 / 1846)) < 0.01


def test_offline_play_history_backfill_preserves_other_device_plays() -> None:
    captured: dict[str, Any] = {}

    class FakeConn:
        async def fetchval(self, sql: str, *args: Any) -> int:
            # Bind by SQL column instead of assuming timestamps are the last arguments.
            columns = sql.split("INSERT INTO music_plays(", 1)[1].split(")", 1)[0].split(",")
            placeholders = sql.split("VALUES (", 1)[1].split(")", 1)[0].split(",")
            binds = {name.strip(): int(slot.strip().removeprefix("$")) - 1
                     for name, slot in zip(columns, placeholders, strict=True)}
            captured["started_at"] = args[binds["started_at"]]
            captured["ended_at"] = args[binds["ended_at"]]
            return 1

    now = datetime.now(timezone.utc)
    two_days_ago = now - timedelta(days=2)
    yesterday = now - timedelta(days=1)

    asyncio.run(
        music_history.record(
            FakeConn(),  # type: ignore[arg-type]
            "owner",
            {
                "play_id": "11111111-2222-4333-8444-555555555555",
                "song": {"id": "s1", "title": "T", "artist": "A", "duration": 200},
                "reason": "ended",
                "listened": 195,
                "position": 198,
                "duration": 200,
                "started_ms": two_days_ago.timestamp() * 1000,
            },
        )
    )
    assert captured["ended_at"] - captured["started_at"] <= timedelta(seconds=210)
    here = [{
        "song_id": "s1", "title": "T", "artist": "A", "album": "", "album_id": "", "duration": 200,
        "listened": 195, "outcome": "finished", "queued_by": "user",
        "started_at": captured["started_at"].isoformat(),
        "ended_at": captured["ended_at"].isoformat(),
    }]
    others = [{"song_id": "s1", "at": yesterday.timestamp(), "title": "T", "artist": "A", "album": "", "album_id": "", "duration": 200}]
    merged = music_history.merge_footprints(here, others)
    assert len(merged) == 2


def test_clean_handoff_aligns_mismatched_song_and_queue_index() -> None:
    queue = [{"id": f"s{i}", "title": f"Song {i}", "artist": "A", "duration": 180} for i in range(1, 81)]
    song90 = {"id": "s90", "title": "Song 90", "artist": "A", "duration": 180}
    cleaned = music_control._clean_handoff({  # noqa: SLF001
        "device": "iphone-yinqi",
        "song": song90,
        "queue": queue,
        "queue_index": 79,
        "position": 73,
        "status": "playing",
    })
    assert cleaned["song"]["id"] == "s90"
    assert cleaned["queue"][cleaned["queue_index"]]["id"] == "s90"


def test_settle_playlist_waits_skips_concurrently_cancelled_row() -> None:
    added_calls: list[tuple[str, list[str]]] = []

    class FakeConn:
        async def fetch(self, sql: str, *args: Any) -> list[dict[str, Any]]:
            return [{
                "id": 42, "playlist_id": "pl-1", "ref": "netease:123", "title": "Song", "artist": "Art",
                "created_at": datetime.now(timezone.utc), "message": "",
            }]

        async def fetchval(self, sql: str, *args: Any) -> Any:
            if "SELECT 1 FROM music_playlist_waits" in sql:
                return None  # 用户在远端查询期间刚取消
            return None

    class FakeOC:
        async def __aenter__(self) -> FakeOC:
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

        async def workflow_jobs(self, limit: int, timeout: float = 8.0) -> dict[str, Any]:
            return {"jobs": [{"ref": "netease:123", "status": "complete", "libraryId": "lib-1"}]}

    class FakeClient:
        async def song(self, sid: str) -> dict[str, Any]:
            return {"id": sid}

        async def playlist_add(self, pid: str, sids: list[str]) -> int:
            added_calls.append((pid, sids))
            return len(sids)

    n = asyncio.run(music_online.settle_playlist_waits(FakeConn(), FakeOC(), FakeClient(), "", "owner"))  # type: ignore[arg-type]
    assert n == 0
    assert added_calls == []


def test_online_unlike_also_unstars_library_song() -> None:
    unstars: list[tuple[str, bool]] = []

    class FakeConn:
        async def execute(self, sql: str, *args: Any) -> None:
            return None

        async def fetchval(self, sql: str, *args: Any) -> Any:
            return "lib-77"

    class FakeClient:
        async def star(self, sid: str, on: bool, kind: str = "id") -> None:
            unstars.append((sid, on))

    out = asyncio.run(music_feedback.like_ingest(FakeConn(), None, FakeClient(), "owner", "online:netease:999", False))
    assert out["state"] == "cancelled"
    assert out.get("libraryId") == "lib-77"
    assert unstars == [("lib-77", False)]


def test_webm_info_rejects_truncated_header_only_file() -> None:
    # 合法头部后缺少 Cluster / SimpleBlock 应直接拒收
    ebml = bytes.fromhex("1a45dfa3") + b"\x80"
    dur = b"\x44\x89\x88" + (180000.0).hex().encode()  # placeholder replaced below
    import struct
    info_body = b"\x44\x89\x88" + struct.pack(">d", 180000.0)
    info = bytes.fromhex("1549a966") + bytes([0x80 | len(info_body)]) + info_body
    codec_body = b"A_OPUS"
    codec = b"\x86" + bytes([0x80 | len(codec_body)]) + codec_body
    track_entry = b"\xae" + bytes([0x80 | len(codec)]) + codec
    tracks = bytes.fromhex("1654ae6b") + bytes([0x80 | len(track_entry)]) + track_entry
    seg_body = info + tracks
    seg = bytes.fromhex("18538067") + bytes([0x80 | len(seg_body)]) + seg_body
    header_only = ebml + seg
    with pytest.raises(music_remux.RemuxError):
        music_remux.webm_info(header_only)
