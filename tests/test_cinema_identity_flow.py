"""Regression cases for ambiguous movie editions, ingestion receipts and release hints."""
import asyncio
import hashlib
import json
from unittest.mock import AsyncMock

import pytest

from hakoniwa import cinema, cinema_media


def stub_client():
    c = cinema.Client.__new__(cinema.Client)
    c.user_id = AsyncMock(return_value="user")
    c.get = AsyncMock()
    return c


@pytest.mark.asyncio
async def test_year_search_prefers_full_title_and_keeps_only_known_labels():
    c = stub_client()
    animated = dict(Id="1", Name="Movie", Type="Movie", ProductionYear=2015, Path="/private/动画电影/movie/file.strm")
    remake = dict(animated, Id="2", ProductionYear=2017, Path="/private/真人电影/other")
    c.get.side_effect = [{"Items": []}, {"Items": [remake, animated]}]
    out = await c.search("Movie (2015)")
    assert [(x["id"], x["kind_label"]) for x in out["items"]] == [("1", "动画电影")]
    assert "private" not in json.dumps(out)
    assert c.get.await_args.kwargs["Years"] == "2015"
    for title in ["2012", "Movie 2015"]:
        c.get.side_effect = [{"Items": [animated]}]
        assert (await c.search(title))["items"]
        assert c.get.await_args.kwargs["SearchTerm"] == title
    c.get.side_effect = [{}, {}, {"Items": [remake, animated]}]
    assert (await c.search("Movie 2004"))["related"] is True


@pytest.mark.asyncio
async def test_alias_and_job_links_require_verified_provider_and_episode():
    c = stub_client()
    movie = dict(Id="1", Type="Movie", ProviderIds={"Tmdb": "364111"})
    series = dict(Id="2", Type="Series", ProviderIds={"Tmdb": "77"})
    c.get.side_effect = [{}, {"Items": [series, movie]}]
    assert [x["id"] for x in (await c.search("The Anthem of the Heart"))["items"]] == ["1"]
    assert c.get.await_args.kwargs["AnyProviderIdEquals"] == "tmdb.364111"
    episode = dict(Id="3", Type="Episode", SeriesId="2", ParentIndexNumber=2, IndexNumber=8)
    for candidate, expected in [(episode, "3"), (dict(episode, SeriesId="8"), "2"),
                                (dict(episode, IndexNumber=9), "2")]:
        jobs = [dict(title="剧 S02E08", status="in_library", tmdb_id=77),
                dict(title="剧", status="in_library", tmdb_id=70),
                dict(title="剧", status="pending", tmdb_id=77)]
        c.get.side_effect = [{"Items": [movie, series]}, {"Items": [candidate]}]
        await c.link_jobs(jobs)
        assert jobs[0]["emby_id"] == expected
        assert (jobs[0].get("episode") == 8) == (expected == "3")
        assert not any("emby_id" in j for j in jobs[1:])


@pytest.mark.parametrize("extra, state", [
    ({"busy": True}, "busy"), ({"classify_rc": None}, "waiting"),
    ({"checked_roots": [{"rc": 0}, {"rc": 1}]}, "failed"),
    ({"strm_sync": {"ok": False}}, "failed"), ({"scrape_rc": 2}, "failed"),
    ({"scrape_queue_count": 1, "scrape_rc": None}, "waiting"), ({"classify_rc": 0}, "indexed"),
])
def test_partial_ingest(extra, state):
    result = cinema_media.ingest_receipt({"ok": True, "classify_rc": 0, **extra})
    assert result["state"] == state
    assert "已入库" not in result["message"]


@pytest.mark.asyncio
async def test_ingest_retry_never_resends_the_title_or_repeats_a_download():
    run_id = "a" * 24
    r = cinema_media.ingest_receipt({"ok": True, "run_id": run_id, "scrape_rc": 1, "classify_rc": 0})
    assert r["retry"] == run_id
    transport = AsyncMock(return_value={"ok": True})
    client = cinema_media.Client(None, transport)
    await client.sync_ingest(title="a different movie", only_root="other", retry_id=r["retry"])
    transport.assert_awaited_once_with("sync_ingest", {"retry_id": run_id})
    unknown = cinema_media.ingest_receipt({"ok": True, "checked_roots": [{"rc": 0, "pending": True}],
                                          "classify_rc": 0})
    assert unknown["state"] == "waiting" and "retry" not in unknown


@pytest.mark.asyncio
async def test_release_index_single_flight_and_last_good_snapshot(monkeypatch):
    conf = cinema.Conf("server", "key", "user", (), cinema_media_ssh="fixture")
    src = {"Path": "fixture?pickcode=Demo"}
    entries = {hashlib.sha256(b"demo").hexdigest(): "[Group] Film Blu-ray"}
    call = AsyncMock(side_effect=[{"ok": True, "revision": "1", "entries": entries},
                                  cinema_media.CinemaMediaError("offline")])
    monkeypatch.setattr(cinema_media.Client, "call", call)
    index = cinema.ReleaseIndex()
    results = await asyncio.gather(*(index.lookup(conf, src, 0.1) for _ in range(5)))
    assert all(cinema.detect_timing_cut(r)[0] == "bd" for r in results)
    call.assert_awaited_once_with("release_index", revision="")
    index.next_check = 0
    assert await index.lookup(conf, src, 0) == results[0]
    await index.task
    assert await index.lookup(conf, src, 0) == results[0]
    assert call.await_args.kwargs == {"revision": "1"}
