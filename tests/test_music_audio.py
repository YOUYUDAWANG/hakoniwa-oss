"""独立跨端曲库音频听感底座与电台融合测试（方案 B，2026-11-27）。"""

from __future__ import annotations

import math
import random
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from hakoniwa import music_audio, music_radio, music_recs
from test_music import PASSWORD, client  # noqa: F401


def _basis_vec(index: int, secondary: tuple[int, float] | None = None) -> list[float]:
    v = [0.0] * music_audio.EMBED_DIM
    v[index] = 1.0
    if secondary is not None:
        v[secondary[0]] = secondary[1]
    norm = math.sqrt(sum(x * x for x in v))
    return [x / norm for x in v]


def test_vec_literal_normalizes_and_validates():
    lit = music_audio.vec_literal([3.0, 4.0] + [0.0] * (music_audio.EMBED_DIM - 2))
    assert lit.startswith("[0.600000,0.800000,0.000000")
    with pytest.raises(ValueError):
        music_audio.vec_literal([1.0, 2.0])
    with pytest.raises(ValueError):
        music_audio.vec_literal([0.0] * music_audio.EMBED_DIM)


@pytest.mark.asyncio(loop_scope="session")
async def test_audio_features_pgvector_similar_vibe_and_radio_integration(pool):
    async with pool.acquire() as conn:
        await conn.execute("DELETE FROM music_audio_features")
        try:
            # 构造 4 首不同听感的曲目：
            # a1, a2: 深夜温柔抒情女声（彼此余弦极高，calm 高、energy 低）
            # a3: 高能乐队摇滚（与 a1 方向正交，energy 高、calm 低）
            # a4: 轻快流行（带轻微抒情重叠）
            await music_audio.upsert(conn, "a1", {
                "file_size": 1000, "duration_sec": 240, "bpm": 96, "energy": 32, "calm": 84,
                "genres": ["日本流行", "抒情"], "moods": ["治愈", "安静"], "language": "日语",
                "embedding": _basis_vec(0),
            })
            await music_audio.upsert(conn, "a2", {
                "file_size": 1100, "duration_sec": 250, "bpm": 92, "energy": 28, "calm": 88,
                "genres": ["日本流行"], "moods": ["温柔", "治愈"], "language": "日语",
                "embedding": _basis_vec(0, (1, 0.2)),
            })
            await music_audio.upsert(conn, "a3", {
                "file_size": 1200, "duration_sec": 210, "bpm": 152, "energy": 90, "calm": 15,
                "genres": ["日系摇滚"], "moods": ["活力", "燃"], "language": "日语",
                "embedding": _basis_vec(5),
            })
            await music_audio.upsert(conn, "a4", {
                "file_size": 1300, "duration_sec": 200, "bpm": 124, "energy": 68, "calm": 45,
                "genres": ["流行"], "moods": ["欢快"], "language": "日语",
                "embedding": _basis_vec(0, (5, 0.8)),
            })

            st = await music_audio.stats(conn, total_library=10)
            assert st["indexed"] == 4
            assert st["with_wiki"] == 4
            assert st["coverage"] == 0.4

            # 1) 相似曲检索：a1 最像 a2，其次 a4，正交的 a3 不满足 min_sim 被过滤
            sims = await music_audio.similar_songs(conn, "a1", limit=5)
            assert [s["id"] for s in sims[:2]] == ["a2", "a4"]
            assert sims[0]["similarity"] > 0.95
            assert "a3" not in {s["id"] for s in sims}

            # 2) 深夜安静度筛选
            calm_list = await music_audio.vibe_songs(conn, min_calm=60.0, max_energy=55.0)
            assert {s["id"] for s in calm_list} == {"a1", "a2"}

            # 3) 文本向量语义检索（指向摇滚方向）
            rock_hits = await music_audio.search_by_vector(conn, _basis_vec(5), limit=2)
            assert rock_hits[0]["id"] == "a3"

            # 4) 百科标签搜索
            tag_hits = await music_audio.vibe_songs(conn, tags=["摇滚"])
            assert [s["id"] for s in tag_hits] == ["a3"]

            # 5) 增量 pending 跳过已索引且大小一致的，保留未索引和大小变更的
            pend = await music_audio.pending_items(conn, [
                {"id": "a1", "size": 1000, "title": "旧歌1"},
                {"id": "a2", "size": 9999, "title": "换文件了"},
                {"id": "a5", "size": 2000, "title": "新歌5"},
            ], limit=10)
            assert pend["done"] == 1
            assert pend["left"] == 2
            assert [x["id"] for x in pend["items"]] == ["a2", "a5"]

            # 6) 电台融合验证：深夜静听应优先召回高 calm 的 a1/a2，并压低高能量吵闹曲 a3
            songs_map = {
                "a1": {"id": "a1", "title": "夜歌1", "artist": "花譜", "duration": 240, "playCount": 5},
                "a2": {"id": "a2", "title": "夜歌2", "artist": "鹿乃", "duration": 250, "playCount": 3},
                "a3": {"id": "a3", "title": "爆裂摇滚", "artist": "結束バンド", "duration": 210, "playCount": 5},
                "a4": {"id": "a4", "title": "轻快流行", "artist": "DAZBEE", "duration": 200, "playCount": 2},
            }

            class MiniLib:
                async def starred_songs(self):
                    return list(songs_map.values())

                async def artist_songs(self, name: str):
                    return [s for s in songs_map.values() if s["artist"] == name]

                async def random_songs(self, n: int = 80):
                    return list(songs_map.values())

                async def song(self, sid: str):
                    return songs_map.get(sid)

            tz = ZoneInfo("Asia/Tokyo")
            now_dt = datetime(2026, 11, 27, 23, 30, tzinfo=tz)
            taste = {"top_artists": [{"artist": "花譜", "minutes": 80}, {"artist": "結束バンド", "minutes": 80}]}
            stations = music_radio.build_stations(taste, None, list(songs_map.values()), [], now_dt)
            res = await music_radio.next_batch(
                MiniLib(),
                station_id="night",
                stations=stations,
                taste=taste,
                library=None,
                plays=[],
                recent=[],
                avoid=set(),
                heard=set(),
                avoided=[],
                local_now=now_dt,
                style="balanced",
                pool=pool,
                count=4,
                rng=random.Random(7),
            )
            order = [s["id"] for s in res["songs"]]
            assert order[0] in ("a1", "a2")
            assert order.index("a3") > order.index("a1")
            assert any(s.get("reasonTag") in ("氛围契合", "听感同频") for s in res["songs"])
        finally:
            await conn.execute("DELETE FROM music_audio_features")


@pytest.mark.asyncio(loop_scope="session")
async def test_audio_http_put_stats_and_similar(client, pool):
    client.post("/api/music/config", json={"user": "demo_user", "password": PASSWORD}, headers=client.h)
    try:
        r1 = client.put("/api/music/audio/s1", json={
            "file_size": 500, "duration_sec": 220, "bpm": 110, "energy": 40, "calm": 75,
            "genres": ["日本流行"], "moods": ["治愈"], "embedding": _basis_vec(2),
        }, headers=client.h)
        assert r1.status_code == 200 and r1.json()["ok"] is True

        r2 = client.put("/api/music/audio/s2", json={
            "file_size": 600, "duration_sec": 215, "bpm": 108, "energy": 42, "calm": 72,
            "embedding": _basis_vec(2, (3, 0.1)),
        }, headers=client.h)
        assert r2.status_code == 200

        # 非法维度返回 400
        bad = client.put("/api/music/audio/s3", json={"embedding": [0.1, 0.2]}, headers=client.h)
        assert bad.status_code == 400

        st = client.get("/api/music/audio/stats").json()
        assert st["ready"] is True and st["indexed"] == 2 and st["with_wiki"] == 1

        sim = client.get("/api/music/audio/similar/s1?hydrate=0&limit=5").json()
        assert sim["song_id"] == "s1"
        assert len(sim["songs"]) == 1 and sim["songs"][0]["id"] == "s2"
        assert sim["songs"][0]["similarity"] > 0.98
    finally:
        async with pool.acquire() as conn:
            await conn.execute("DELETE FROM music_audio_features")
            await conn.execute("DELETE FROM settings WHERE key LIKE 'music.%'")
