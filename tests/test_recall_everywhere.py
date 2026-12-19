"""计划阶段 3.3：一次问完的「找」。recall 扩到账本、日历、人和往来、听歌、项目和派活、对话里的文件、年轮；
不指定域时每个域最多给 3 条，带来源。一个域读不到不拖垮别的域。"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

from hakoniwa import domains, sense_distill
from hakoniwa.seal import Sealer


class FakeNenrin:
    def __init__(self, fail: bool = False):
        self.fail = fail

    async def call_tool(self, tool, /, **args):
        if self.fail:
            raise RuntimeError("年轮连不上")
        assert tool == "search_facts"
        return {"facts": [{"id": 9, "version": 3, "source_kind": "agent_report", "project": "煤炉", "category": "decision", "text": f"关于{args['query']}的一条记录", "evidence_date": "2026-11-10"}]}


@pytest.mark.asyncio(loop_scope="session")
async def test_recall_reaches_every_domain(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    today = date.today()
    async with pool.acquire() as c:
        await domains.create(c, domains.COLLECTIONS["transactions"], {"on_date": today.isoformat(), "direction": "支出", "amount": 4200,
                                                                     "currency": "JPY", "category": "餐饮", "merchant": "京都居酒屋"}, sealer, "test", "fixture")
        start = datetime.now(timezone.utc) + timedelta(days=3)
        await c.execute("""INSERT INTO calendar_events(id, account, calendar_id, event_id, summary, location, start_at, end_at, sync_state)
                           VALUES ('a/p/k', 'me@example.com', 'primary', 'k', $1, $2, $3, $4, 'synced')""",
                        sealer.seal("京都出差"), sealer.seal("京都站"), start, start + timedelta(hours=2))
        pid = (await domains.create(c, domains.COLLECTIONS["people"], {"name": "京都的阿部", "relation": "朋友"}, sealer, "test", "fixture"))["id"]
        await domains.create(c, domains.COLLECTIONS["interactions"], {"person_id": pid, "on_date": today.isoformat(), "summary": "一起去京都吃拉面"},
                             sealer, "test", "fixture")
        await c.execute("INSERT INTO music_plays(owner, play_id, song_id, title, artist, album, reason, outcome, started_at) VALUES ('o', 'p1', 's1', '京都の夜', '某歌手', '专辑', 'ended', 'finished', now())")
        await c.execute("INSERT INTO project_digests(project, status, stage_summary, updated_at) VALUES ('京都旅行', 'active', '在订京都的酒店', now())")
        await c.execute("INSERT INTO chat_files(id, name, mime, size, data, text) VALUES ('f1', $1, 'text/plain', 3, $2, $3)",
                        sealer.seal("行程.txt"), b"abc", sealer.seal("第二天去京都的伏见稻荷"))
        out = await sense_distill.recall(c, sealer, query="京都", use_semantic=False, nenrin=FakeNenrin())
        broken = await sense_distill.recall(c, sealer, query="京都", domains=["ledger", "nenrin"], use_semantic=False, nenrin=FakeNenrin(fail=True))
    got = {h["domain"] for h in out["hits"]}
    fact = next(h for h in out["hits"] if h["domain"] == "nenrin")
    assert fact["ref"] == "nenrin:9" and fact["version"] == 3
    assert fact["source_kind"] == "agent_report"
    assert {"ledger", "calendar", "people", "music", "projects", "files", "nenrin"} <= got, got
    assert all(sum(1 for h in out["hits"] if h["domain"] == d) <= 3 for d in got)          # 每个域最多 3 条
    assert all(h["ref"] and h["excerpt"] for h in out["hits"])                              # 每条带来源
    assert any("京都居酒屋" in h["excerpt"] for h in out["hits"] if h["domain"] == "ledger")
    assert [h["domain"] for h in broken["hits"]] == ["ledger"] and "nenrin" in broken["unavailable"]


@pytest.mark.asyncio
async def test_public_identity_preserves_version_and_never_replays_expired_facts(settings):
    import httpx
    from hakoniwa.nenrin import NenrinClient

    responses = iter((
        httpx.Response(200, json={"result": {"structuredContent": {"identity": [
            {"id": 42, "version": 2, "text": "练习时少给提示", "evidence_date": "2026-12-01"}
        ]}}}),
        httpx.Response(503),
        httpx.Response(200, json={"result": {"structuredContent": {"identity": []}}}),
    ))
    client = NenrinClient(settings, httpx.MockTransport(lambda _: next(responses)))
    try:
        first = await client.identity()
        assert await client.identity() == first
        assert await client.identity(ttl_seconds=0) == []
        assert await client.identity() == []
        assert first[0]["version"] == 2
    finally:
        await client.aclose()
