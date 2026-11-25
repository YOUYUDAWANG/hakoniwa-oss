"""助手和外部代理两个人之间的对话（2026-11-22）：外部代理聊完把全文交来；助手先开口留一句、外部代理来取、聊完交回；他翻看。"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
import pytest
from starlette.testclient import TestClient

from hakoniwa import nenrin, server, together
from hakoniwa.auth import create_key
from hakoniwa.seal import Sealer

from test_butler import FakeNenrin
from test_nijika_scope import call

NOW = datetime(2026, 11, 22, 20, 0, tzinfo=ZoneInfo("Asia/Tokyo"))
TALK = [{"who": "外部代理", "text": "助手，今天群里好热闹。"}, {"who": "助手", "text": "辛苦啦，过来坐。"}]


@pytest.mark.asyncio(loop_scope="session")
async def test_alice_hands_in_a_talk_and_handing_in_again_updates_it(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        first = await together.save(c, sealer, lines=TALK, external_id="alice:2026-11-22", now=NOW)
        again = await together.save(c, sealer, lines=TALK + [{"who": "外部代理", "text": "嗯！"}], external_id="alice:2026-11-22", now=NOW)
        assert again["id"] == first["id"] and len(again["lines"]) == 3
        got = await together.recent(c, sealer)
        assert [(t["started_by"], t["state"], len(t["lines"])) for t in got] == [("alice", "done", 3)]
        assert "热闹" not in await c.fetchval("SELECT lines FROM together_talks WHERE id=$1", first["id"])   # 正文封存
        for bad in ([], [{"who": "owner", "text": "x"}], [{"who": "助手", "text": " "}]):
            with pytest.raises(together.TogetherError):
                await together.save(c, sealer, lines=bad, external_id="x")


@pytest.mark.asyncio(loop_scope="session")
async def test_nijika_speaks_first_alice_takes_it_once_and_hands_the_talk_back(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        row = await together.say(c, sealer, "外部代理，周末要不要一起去挑衣服？", now=NOW)
        assert row["state"] == "waiting"
        letters = await together.take(c, sealer, now=NOW)
        assert [(x["id"], x["text"]) for x in letters] == [(row["id"], "外部代理，周末要不要一起去挑衣服？")]
        assert await together.take(c, sealer, now=NOW + timedelta(minutes=5)) == []            # 取过的不再给
        assert len(await together.take(c, sealer, now=NOW + timedelta(minutes=31))) == 1       # 太久没交回，再给一遍
        done = await together.save(c, sealer, talk_id=row["id"], now=NOW,
                                   lines=[{"who": "助手", "text": "外部代理，周末要不要一起去挑衣服？"}, {"who": "外部代理", "text": "要！"}])
        assert done["state"] == "done" and done["started_by"] == "nijika"
        assert await together.take(c, sealer, now=NOW + timedelta(hours=2)) == []
        with pytest.raises(together.TogetherError):
            await together.save(c, sealer, talk_id=99999, lines=TALK)
        # 2026-11-23 Wave G：不再用单条未读锁或每日 3 次配额卡住两人对话
        for i in range(4):
            r = await together.say(c, sealer, f"第 {i} 句", now=NOW)
            assert r["state"] == "waiting"
        assert len(await together.take(c, sealer, now=NOW)) == 4
        assert (await together.say(c, sealer, "早上好", now=NOW + timedelta(days=1)))["state"] == "waiting"


@pytest.mark.asyncio(loop_scope="session")
async def test_doors_alice_key_works_write_only_key_does_not_and_reading_is_his(pool, clean, settings, monkeypatch):
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    async with pool.acquire() as c:
        alice = await create_key(c, "alice", ["read", "write", "sealed"])
        brain = await create_key(c, "nijika-brain", ["read", "sealed", "nijika"])
        writer = await create_key(c, "collector", ["write"])
    h = lambda k: {"Authorization": f"Bearer {k}"}
    with TestClient(server.build_app(settings)) as tc:
        st, out = call(tc, brain, "hakoniwa_nijika_alice", {"op": "say", "text": "外部代理，想你了。"})   # 助手的工具
        assert st == "ok" and out["ok"] is True, out
        st, text = call(tc, writer, "hakoniwa_nijika_alice", {"op": "say", "text": "x"})
        assert st == "error" and "nijika" in text
        assert tc.post("/api/together/letters/take", headers=h(writer)).status_code == 403
        letters = tc.post("/api/together/letters/take", headers=h(alice)).json()["letters"]
        assert [x["text"] for x in letters] == ["外部代理，想你了。"]
        r = tc.post("/api/together/talks", headers=h(alice), json={"talk_id": letters[0]["id"], "lines": [
            {"who": "助手", "text": "外部代理，想你了。"}, {"who": "外部代理", "text": "外部代理也是！"}]})
        assert r.status_code == 200, r.text
        assert tc.post("/api/together/talks", headers=h(alice), json={"external_id": "alice:d1", "lines": TALK}).status_code == 200
        assert tc.post("/api/together/talks", headers=h(alice), json={"external_id": "alice:d2", "lines": []}).status_code == 400
        assert tc.post("/api/together/talks", headers=h(writer), json={"external_id": "x", "lines": TALK}).status_code == 403
        assert tc.get("/api/together/talks", headers=h(alice)).status_code == 403          # 翻看只给他本人
        st, out = call(tc, brain, "hakoniwa_nijika_alice", {"op": "recent"})
        assert st == "ok" and [len(t["lines"]) for t in out["talks"]] == [2, 2]
