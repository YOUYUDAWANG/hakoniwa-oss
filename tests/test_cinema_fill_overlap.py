"""Synthetic fill plans on separate PG sessions. No real upstream or chat model."""
import asyncio
from datetime import date

import pytest

from hakoniwa import cinema_curator, cinema_media, server
from hakoniwa.auth import create_key
from test_plain_chat import Gateway, chat_clean, running


@pytest.mark.asyncio(loop_scope="session")
async def test_simultaneous_fill_claims_full_capped_plan(pool, settings, chat_clean, monkeypatch):
    entered, release = asyncio.Event(), asyncio.Event()
    episodes, sent = [6, 2], []

    async def media(op, payload):
        if op == "library_audit":
            return {"ok": True, "missing_episodes": [
                {"title": "纸船", "season": 1, "tmdb_id": 11, "missing_episodes": episodes.copy()}]}
        assert op == "save_source"
        sent.append(payload["title"])
        if len(sent) == 1:
            entered.set()
            await release.wait()
        return {"ok": True}

    async with running(settings, monkeypatch, Gateway()) as ac:
        monkeypatch.setattr(server.state, "cinema_media_transport", media, raising=False)
        async with pool.acquire() as conn:
            key = await create_key(conn, "cinema-fixture", ["read", "nijika", "sealed"])
        headers = {"Accept": "application/json, text/event-stream", "Authorization": "Bearer " + key}

        async def request(**args):
            params = {"name": "hakoniwa_nijika_cinema", "arguments": {"op": "fill_missing", "title": "纸船", **args}}
            resp = await ac.post("/mcp", headers=headers,
                                 json={"jsonrpc": "2.0", "method": "tools/call", "id": 1, "params": params})
            assert resp.status_code == 200
            return resp.json()["result"]["structuredContent"]

        first = asyncio.create_task(request())
        try:
            await asyncio.wait_for(entered.wait(), 5)
            for order in ([6, 2], [2, 6]):
                episodes[:] = order
                busy = await asyncio.wait_for(request(), 5)
                assert not busy["ok"] and not busy["verified"]
                assert not busy["submitted"] and not busy["duplicates"] and not busy["failed"]
                assert busy["local_busy"] == [{"title": f"纸船 第{n}集"} for n in order]
            episodes[:] = [6, 7, 8]
            partial = await request(limit=2)
            assert not partial["ok"] and partial["local_busy"] == [{"title": "纸船 第6集"}]
            assert [job["title"] for job in partial["submitted"]] == ["纸船 第7集"]
        finally:
            release.set()
            first_out = await first
        assert first_out["ok"] and sent == ["纸船 第6集", "纸船 第7集", "纸船 第2集"]
        assert await pool.fetchval("SELECT count(*) FROM cinema_media_jobs") == 3
        # The lock is not a permanent veto against a new independent attempt.
        assert (await request(limit=1))["ok"] and len(sent) == 4


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("failure", ["cancel", "timeout", "exception"])
async def test_fill_release_isolation_and_lost_receipt(pool, clean, settings, failure):
    entered, release = asyncio.Event(), asyncio.Event()
    sent = []

    async def fill(conn, owner, tmdb=11):
        async def media(op, payload):
            if op == "library_audit":
                return {"ok": True, "missing_episodes": [
                    {"title": "纸船", "season": 1, "tmdb_id": tmdb, "missing_episodes": [3, 5]}]}
            assert op == "save_source"
            sent.append((owner, tmdb, payload["title"]))
            if len(sent) == 1:
                entered.set()
                await release.wait()
                if failure == "timeout":
                    raise cinema_media.CinemaMediaError("断线")
                raise RuntimeError("synthetic")
            return {"ok": True}

        return await cinema_curator.maintain(
            conn, None, date(2026, 1, 1), sub_action="fill_missing", owner=owner, emby=None,
            media_client=cinema_media.Client(settings, media), title="纸船")

    async with pool.acquire() as a, pool.acquire() as b:
        first = asyncio.create_task(fill(a, "owner:dev"))
        try:
            await asyncio.wait_for(entered.wait(), 5)
            assert not (await fill(b, "owner"))["ok"]
            assert (await fill(b, "independent"))["ok"]
            assert (await fill(b, "owner", 12))["ok"]
        finally:
            if failure == "cancel":
                first.cancel()
            release.set()
            if failure == "timeout":
                out = await first
                assert not out["ok"] and out["unconfirmed"] == {"title": "纸船 第3集"}
                assert not out["failed"] and not out["submitted"]
            else:
                with pytest.raises(asyncio.CancelledError if failure == "cancel" else RuntimeError):
                    await first
        assert len(sent) == 5 and not await b.fetchval("SELECT count(*) FROM cinema_media_jobs WHERE owner='owner:dev'")
        assert (await fill(b, "owner"))["ok"]
        assert not await a.fetchval("SELECT count(*) FROM pg_locks WHERE pid=pg_backend_pid() AND locktype='advisory'")
