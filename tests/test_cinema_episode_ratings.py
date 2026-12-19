"""单集 IMDb 离线索引、番剧 Bangumi 讨论热议集、发现页单集评分与片库豆瓣/Bangumi 补齐测试。"""
from __future__ import annotations

import io
import pytest
import httpx

from hakoniwa import cinema, cinema_discovery, cinema_imdb, cinema_ratings


def _build_imdb_fixtures(monkeypatch):
    ratings_tsv = io.BytesIO(
        b"tconst\taverageRating\tnumVotes\n"
        b"tt0903747\t9.5\t2200000\n"
        b"tt0959621\t9.0\t45000\n"
        b"tt1054724\t8.6\t32000\n"
        b"tt2301451\t10.0\t230000\n"
        b"tt9990001\t9.9\t5\n"  # 票数低于门槛
        b"tt9990002\t8.4\t350\n"  # 特别篇自身带 ttID
    )
    ratings_buf = io.BytesIO()
    assert cinema_imdb.build(ratings_tsv, ratings_buf) == 6
    ratings_bytes = ratings_buf.getvalue()
    ratings_map = {
        tid: (sc, votes)
        for tid, sc, votes in cinema_imdb.ROW.iter_unpack(ratings_bytes)
    }

    ep_tsv = io.BytesIO(
        b"tconst\tparentTconst\tseasonNumber\tepisodeNumber\n"
        b"tt0959621\ttt0903747\t1\t1\n"
        b"tt1054724\ttt0903747\t1\t2\n"
        b"tt2301451\ttt0903747\t5\t14\n"
        b"tt9990001\ttt0903747\t1\t3\n"
        b"tt0000999\ttt0903747\t1\t4\n"  # 无评分记录应跳过
        b"tt9990002\ttt0903747\t0\t1\n"  # S00 不进季集索引
        b"tt0959621\ttt0903747\t\\N\t\\N\n"
    )
    ep_buf = io.BytesIO()
    assert cinema_imdb.build_episodes(ep_tsv, ep_buf, ratings_map) == 4
    monkeypatch.setattr(cinema_imdb, "_current", ratings_bytes)
    monkeypatch.setattr(cinema_imdb, "_ep_current", ep_buf.getvalue())


def test_imdb_episode_lookup_and_series_scan(monkeypatch):
    _build_imdb_fixtures(monkeypatch)

    ep1 = cinema_imdb.lookup_episode("tt0903747", 1, 1)
    assert ep1 == {"source": "imdb", "score": 9.0, "votes": 45000, "imdb_id": "tt0959621"}

    # 低票数单集过滤
    assert cinema_imdb.lookup_episode("tt0903747", 1, 3) is None
    assert cinema_imdb.lookup_episode("tt0903747", 1, 3, min_votes=1)["score"] == 9.9

    # S00 特别篇不盲配，但自带单集 ttID 可精确命中
    assert cinema_imdb.lookup_episode("tt0903747", 0, 1) is None
    sp = cinema_imdb.lookup_episode("tt0903747", 0, 1, ep_imdb_id="tt9990002")
    assert sp == {"source": "imdb", "score": 8.4, "votes": 350, "imdb_id": "tt9990002"}

    # 全剧与单季扫描
    all_eps = cinema_imdb.series_episodes("tt0903747")
    assert [(e["season"], e["episode"], e["score"]) for e in all_eps] == [
        (1, 1, 9.0),
        (1, 2, 8.6),
        (5, 14, 10.0),
    ]
    s1 = cinema_imdb.series_episodes("tt0903747", season=1)
    assert len(s1) == 2 and s1[0]["imdb_id"] == "tt0959621"


def test_bangumi_episode_buzz_marks_standout_hot_episodes():
    # 中位数 50，第 8 集 135 条明显飙升 -> 热议集
    raw = [
        {"type": 0, "ep": 1, "comment": 52},
        {"type": 0, "ep": 2, "comment": 48},
        {"type": 0, "ep": 3, "comment": 50},
        {"type": 0, "ep": 4, "comment": 45},
        {"type": 0, "ep": 5, "comment": 55},
        {"type": 0, "ep": 8, "comment": 135},
        {"type": 1, "ep": 1, "comment": 999},  # SP 不参与正片统计
    ]
    buzz = cinema_discovery.compute_episode_buzz(raw)
    assert buzz[8] == {"source": "bangumi", "comments": 135, "hot": True}
    assert buzz[1]["hot"] is False
    assert 999 not in [v["comments"] for v in buzz.values()]

    # 不足 4 集时不误标热议
    short = cinema_discovery.compute_episode_buzz([
        {"type": 0, "ep": 1, "comment": 30},
        {"type": 0, "ep": 2, "comment": 120},
    ])
    assert short[2]["hot"] is False and short[2]["comments"] == 120


def test_episode_row_prefers_imdb_and_falls_back_to_bangumi_buzz(monkeypatch):
    _build_imdb_fixtures(monkeypatch)
    buzz = {1: {"source": "bangumi", "comments": 120, "hot": True}, 9: {"source": "bangumi", "comments": 210, "hot": True}}

    ep_with_imdb = cinema.episode_row(
        {"Id": "e1", "Type": "Episode", "Name": "Pilot", "ParentIndexNumber": 1, "IndexNumber": 1},
        series_imdb_id="tt0903747",
        buzz_map=buzz,
    )
    assert ep_with_imdb["ep_rating"]["score"] == 9.0
    assert "ep_buzz" not in ep_with_imdb

    ep_no_imdb = cinema.episode_row(
        {"Id": "e9", "Type": "Episode", "Name": "神回", "ParentIndexNumber": 1, "IndexNumber": 9},
        series_imdb_id="tt0903747",
        buzz_map=buzz,
    )
    assert "ep_rating" not in ep_no_imdb
    assert ep_no_imdb["ep_buzz"] == {"source": "bangumi", "comments": 210, "hot": True}


def test_anime_card_uses_cached_bangumi_and_marks_is_anime(monkeypatch, tmp_path):
    monkeypatch.setattr(cinema_discovery, "_BGM_MATCH_ROOT", tmp_path)
    cinema_discovery._bgm_match_mem.clear()
    key = cinema_discovery._bgm_match_key("药屋少女的呢喃", "薬屋のひとりごと", 2023)
    cinema_discovery._save_bgm_match(key, {"id": 420628, "score": 7.9, "votes": 8000}, 3600)

    item = {
        "Id": "a1",
        "Type": "Series",
        "Name": "药屋少女的呢喃",
        "OriginalTitle": "薬屋のひとりごと",
        "ProductionYear": 2023,
        "Genres": ["动画", "悬疑"],
        "Overview": "后宫解谜日常",
        "ProviderIds": {"Imdb": "tt26743760"},
    }
    row = cinema.card(item)
    assert row["is_anime"] is True
    assert "Bangumi 7.9" in row["score"]


@pytest.mark.asyncio
async def test_discovery_tv_and_anime_detail_include_episode_ratings_and_buzz(monkeypatch):
    _build_imdb_fixtures(monkeypatch)
    cinema_discovery._cache.clear()

    class FakeMedia:
        transport = "test"

        async def call(self, op, **kwargs):
            if op == "discover_title":
                return {
                    "kind": "tv",
                    "id": 1396,
                    "title": "绝命毒师",
                    "imdb_id": "tt0903747",
                    "seasons": [{"number": 1, "name": "第 1 季", "count": 7}, {"number": 5, "name": "第 5 季", "count": 16}],
                }
            if op == "match_anime":
                return {
                    "tmdb_id": 1396,
                    "target_kind": "tv",
                    "imdb_id": "tt0903747",
                    "seasons": [{"number": 1, "name": "第 1 季", "count": 12}],
                }
            return {}

    def bgm_handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/subjects/999"):
            return httpx.Response(200, json={"id": 999, "type": 2, "name": "TestAnime", "name_cn": "测试番", "date": "2026-04-01", "rating": {"score": 8.2, "total": 500}})
        if path.endswith("/subjects/999/persons") or path.endswith("/subjects/999/characters"):
            return httpx.Response(200, json=[])
        if path.endswith("/episodes"):
            if request.url.params.get("limit") == "1":
                return httpx.Response(200, json={"total": 12, "data": []})
            return httpx.Response(200, json={"data": [
                {"type": 0, "ep": 1, "comment": 45},
                {"type": 0, "ep": 2, "comment": 42},
                {"type": 0, "ep": 3, "comment": 48},
                {"type": 0, "ep": 4, "comment": 50},
                {"type": 0, "ep": 5, "comment": 160},
            ]})
        return httpx.Response(404)

    cat = cinema_discovery.Catalogue(FakeMedia(), transport=httpx.MockTransport(bgm_handler))
    tv = await cat.detail("tv", 1396)
    assert len(tv["episode_ratings"]) == 3
    assert tv["seasons"][0]["avg_score"] == 8.8
    assert tv["seasons"][1]["avg_score"] == 10.0

    an = await cat.detail("anime", 999)
    assert len(an["episode_ratings"]) == 2  # season 1 filtered
    assert any(e["episode"] == 5 and e["hot"] is True for e in an["episode_buzz"])


@pytest.mark.asyncio
async def test_refresh_library_douban_batches_missing_tt_ids(monkeypatch, tmp_path):
    monkeypatch.setattr(cinema_ratings, "ROOT", tmp_path)
    cinema_ratings._refreshing.clear()
    seen_calls = []

    class FakeCat:
        async def call(self, op, **kwargs):
            seen_calls.append((op, kwargs))
            return {
                "rows": {
                    "tt1111111": {"imdb_id": "tt1111111", "douban": {"imdb_id": "tt1111111", "score": 8.4, "votes": 1200, "season": ""}},
                }
            }

    cinema_ratings.refresh_library_douban(FakeCat(), [{"imdb_id": "tt1111111"}, {"imdb_id": "tt1111111"}, {"imdb_id": None}])
    if cinema_ratings._tasks:
        await list(cinema_ratings._tasks)[0]
    assert seen_calls == [("rating_batch", {"keys": ["tt1111111"]})]
    assert cinema_ratings.read("tt1111111")["douban"]["score"] == 8.4
