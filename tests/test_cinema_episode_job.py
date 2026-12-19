"""The exact leased episode, not a series-level match, determines a job's library status."""
from datetime import date

import pytest

from hakoniwa import cinema_media


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("override", [
    {"ok": False}, {"error": "unavailable"}, {"stale": True}, {"partial": True},
    {"title": "纸船归航"}, {"tmdb_id": 12}, {"requested_episode": 9}, {"requested_season": 1},
    {"seasons": {"S01": [3], "S02": [1]}}, {"seasons": {}}, {"requested_episode": None},
])
async def test_unverified_episode_leaves_original_receipt(pool, clean, settings, override):
    observed = {"recognized": True, "title": "纸船", "tmdb_id": 11, "requested_episode": 3,
                "requested_season": 2, "in_library": True, "episodes": [3], "seasons": {"S02": [3]}, **override}

    async def source(op, args):
        assert op == "library_check"
        return observed

    async with pool.acquire() as c:
        await cinema_media.record_job(c, "owner", date(2026, 1, 1), title="纸船 S02E03", pick=1, result={"ok": True})
        await c.execute("UPDATE cinema_media_jobs SET tmdb_id=11 WHERE owner='owner'")
        before = await cinema_media.list_jobs(c, "owner")
        out = await cinema_media.refresh_jobs(c, cinema_media.StatusClient(settings, source), "owner")
        assert not out["updated"] and not out["details"][0]["verified"] and "item" in out["details"][0]["error"]
        assert await cinema_media.list_jobs(c, "owner") == before
        direct = cinema_media.status_library_check("纸船 S02E03", observed, before)
        assert not direct["verified"] and "in_library" not in direct


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("job,season", [("纸船 第3集", 1), ("纸船 S02E03", 2), ("纸船 第2季第3集", 2)])
async def test_confirmed_episode_only_uses_its_own_season(pool, clean, settings, job, season):
    async def source(op, args):
        return {"recognized": True, "title": "纸船", "tmdb_id": 11, "requested_episode": 3,
                "requested_season": season, "in_library": True, "episodes": [1, 2],
                "seasons": {f"S{season:02d}": [1, 2, 3]}}

    async with pool.acquire() as c:
        await cinema_media.record_job(c, "owner", date(2026, 1, 1), title=job, pick=1, result={"ok": True})
        out = await cinema_media.refresh_jobs(c, cinema_media.StatusClient(settings, source), "owner")
        assert out["updated"] == 1 and out["details"][0]["episodes"] == [1, 2, 3]
        row, = await cinema_media.list_jobs(c, "owner")
        assert row["status"] == "in_library" and row["tmdb_id"] == 11
        assert not cinema_media.catalog_link_allowed(row)


def test_catalog_can_still_link_non_episode_library_jobs():
    assert cinema_media.catalog_link_allowed({"title": "纸船", "status": "in_library"})
    assert not cinema_media.catalog_link_allowed({"title": "纸船", "status": "submitted"})


def test_unverified_negative_is_not_evidence_of_a_missing_episode():
    negative = {"recognized": True, "title": "纸船", "tmdb_id": 11, "requested_episode": 3,
                "requested_season": 2, "in_library": False, "seasons": {"S02": [1, 2]}}
    title = "纸船 S02E03"
    assert cinema_media.status_library_check(title, negative, [])["in_library"] is False
    for override in ({"title": "纸船归航"}, {"stale": True}, {"requested_season": 1},
                     {"seasons": {"S02": [3]}}, {"error": "断线"}):
        out = cinema_media.status_library_check(title, {**negative, **override}, [])
        assert not out["verified"] and "in_library" not in out


@pytest.mark.asyncio(loop_scope="session")
async def test_missing_episode_shows_only_its_season_without_rewriting_source(pool, clean, settings):
    title = "纸船 S02E07"
    observed = {"recognized": True, "title": "纸船", "tmdb_id": 11, "requested_episode": 7,
                "requested_season": 2, "in_library": False, "episodes": [7], "seasons": {"S01": [7], "S02": [2]}}

    async def source(op, args):
        return observed

    async with pool.acquire() as c:
        await cinema_media.record_job(c, "owner", date(2026, 1, 1), title=title, pick=1, result={"ok": True})
        out = await cinema_media.refresh_jobs(c, cinema_media.StatusClient(settings, source), "owner")
        row, = await cinema_media.list_jobs(c, "owner")
        assert row["status"] == "offline" and out["details"][0]["episodes"] == [2]
        assert "第2季第7集" in row["message"] and "[2]" in row["message"] and "[7]" not in row["message"]
        checked = cinema_media.status_library_check(title, observed, [row])
        assert checked["episodes"] == [2] and checked["seasons"] == {"S02": [2]}
        assert observed["episodes"] == [7] and "S01" in observed["seasons"]


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("bound_at_submit", [True, False])
async def test_same_name_response_does_not_replace_known_episode_identity(pool, clean, settings, monkeypatch, bound_at_submit):
    import asyncio

    entered, release = asyncio.Event(), asyncio.Event()
    title = "铃霜列车 第3集"

    def check(show, in_library):
        return {"recognized": True, "title": "铃霜列车", "tmdb_id": show, "requested_episode": 3,
                "requested_season": 1, "in_library": in_library, "seasons": {"S01": [3] if in_library else []}}

    async def stale(op, args):
        entered.set()
        await asyncio.wait_for(release.wait(), 4)
        return check(9208, True)

    async def fresh(op, args):
        return check(9207, False)

    if bound_at_submit:
        from hakoniwa import mcp_tools
        from test_nijika_cinema_media import _ctx, _state, _who

        async def submit(op, args):
            if op == "library_audit":
                return {"ok": True, "missing_episodes": [{"title": "铃霜列车", "tmdb_id": 9207,
                                                          "season": 1, "missing_episodes": [3]}]}
            assert op == "save_source" and args["title"] == title
            return {"ok": True, "title": title}

        monkeypatch.setattr(mcp_tools, "_state", _state(pool, settings, submit))
        started = await mcp_tools.hakoniwa_nijika_cinema("maintain", _ctx(_who()), action="fill_missing",
                                                         title="铃霜列车", tmdb_id=9207)
        assert started["ok"] and len(started["submitted"]) == 1 and not started["verified"]

    async with pool.acquire() as conn, pool.acquire() as other:
        if not bound_at_submit:
            await cinema_media.record_job(conn, "owner", date(2026, 1, 1), title=title,
                                          pick=1, result={"ok": True})
        old = asyncio.create_task(cinema_media.refresh_jobs(conn, cinema_media.Client(settings, stale), "owner"))
        try:
            await asyncio.wait_for(entered.wait(), 4)
            if not bound_at_submit:
                await cinema_media.refresh_jobs(other, cinema_media.Client(settings, fresh), "owner")
        finally:
            release.set()
            out = await old
        row, = await cinema_media.list_jobs(conn, "owner")
        assert row["tmdb_id"] == 9207
        assert row["status"] == ("submitted" if bound_at_submit else "offline")
        assert not out["updated"] and not out["details"][0]["verified"]
        assert "episodes" not in out["details"][0]


@pytest.mark.parametrize("quoted", ["铃霜列车 第3集", "铃霜列车 第1季第3集", "铃霜列车 S01E03"])
def test_status_matches_episode_identity_across_notations(quoted):
    check = {"recognized": True, "title": "铃霜列车", "tmdb_id": 9208, "requested_episode": 3,
             "requested_season": 1, "in_library": True, "seasons": {"S01": [3]}}
    jobs = [{"title": "铃霜列车 第3集", "tmdb_id": 9207}, {"title": "铃霜列车 第4集", "tmdb_id": 9208}]
    verify = cinema_media.status_library_check
    assert not verify(quoted, check, jobs)["verified"]
    assert not verify(quoted, check, [], expected_tmdb_id=9207)["verified"]
    assert verify(quoted, check, jobs, expected_tmdb_id=9208)["tmdb_id"] == 9208
    both = jobs + [{"title": "铃霜列车 S01E03", "tmdb_id": 9208}]
    assert not verify(quoted, check, both)["verified"]
    assert verify(quoted, {**check, "tmdb_id": 9207}, jobs)["tmdb_id"] == 9207
