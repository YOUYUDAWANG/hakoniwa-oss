"""跨年日记检索：不限最近 80 篇；语义结果须回指原文；observation 不冒充设计说明。"""

from __future__ import annotations

from datetime import date, datetime, timezone
from types import SimpleNamespace

import httpx
import pytest

from hakoniwa import life_recall, sense_distill
from hakoniwa.auth import Principal
from hakoniwa.seal import Sealer

PREFIX = "/v1/default/banks/alife"


@pytest.fixture
def sealer(settings) -> Sealer:
    return Sealer(settings.seal_key.get_secret_value())


async def _seed_journals(conn, sealer: Sealer) -> dict[str, int]:
    """合成样本：故意让「旧」日记排在最近 80 篇之外。不写真实私人原文。"""
    ids: dict[str, int] = {}
    # 81 篇填充物（新→旧），把目标旧篇挤出「最近 80」
    for i in range(81):
        d = date(2025, 1, 1).toordinal() + i
        on = date.fromordinal(d)
        await conn.execute(
            "INSERT INTO journal(on_date, mood, body, created_by, source) VALUES ($1, 3, $2, 'test', 'test')",
            on, sealer.seal(f"filler entry {i} noise noise"),
        )
    # 目标旧日记：2021，主题词可控
    rid = await conn.fetchval(
        "INSERT INTO journal(on_date, mood, body, created_by, source) VALUES ($1, 4, $2, 'test', 'test') RETURNING id",
        date(2021, 9, 1),
        sealer.seal("合成测例：想做一个会呼吸的角色，让她在虚拟世界里慢慢活起来。"),
    )
    ids["old_role"] = int(rid)
    # 另一篇更早、另一主题
    rid2 = await conn.fetchval(
        "INSERT INTO journal(on_date, mood, body, created_by, source) VALUES ($1, 2, $2, 'test', 'test') RETURNING id",
        date(2020, 3, 15),
        sealer.seal("合成测例：煤炉补货节奏和库存对不上，先记一笔。"),
    )
    ids["old_shop"] = int(rid2)
    return ids


@pytest.mark.asyncio(loop_scope="session")
async def test_journal_beyond_recent_80(pool, sealer):
    async with pool.acquire() as conn:
        ids = await _seed_journals(conn, sealer)
        # 旧实现 LIMIT 80 会漏掉；新检索应命中
        out = await life_recall.recall_journals(
            conn, sealer, "角色 虚拟世界", use_semantic=False, limit=5,
        )
    assert out["ok"]
    refs = [h["ref"] for h in out["hits"]]
    assert f"journal:{ids['old_role']}" in refs
    hit = next(h for h in out["hits"] if h["ref"] == f"journal:{ids['old_role']}")
    assert hit["trust"] == "user_confirmed"
    assert hit["on_date"] == "2021-09-01"
    assert hit["completeness"] == "full"
    assert "虚拟世界" in hit["excerpt"]
    assert out["keyword"]["scanned"] > 80


@pytest.mark.asyncio(loop_scope="session")
async def test_journal_date_range_and_and_keywords(pool, sealer):
    async with pool.acquire() as conn:
        ids = await _seed_journals(conn, sealer)
        # 日期窗排除 2021
        out = await life_recall.recall_journals(
            conn, sealer, "角色", from_day="2020-01-01", to_day="2020-12-31",
            use_semantic=False, limit=5,
        )
        assert all(h["ref"] != f"journal:{ids['old_role']}" for h in out["hits"])
        # 多词 AND：两词都在才中
        out2 = await life_recall.recall_journals(
            conn, sealer, "煤炉 库存", use_semantic=False, limit=5,
        )
    assert any(h["ref"] == f"journal:{ids['old_shop']}" for h in out2["hits"])


@pytest.mark.asyncio(loop_scope="session")
async def test_semantic_verifies_against_postgres(pool, sealer, settings):
    """语义返回 journal:id 时必须能打开原文；observation 无锚点则 uncertain。"""
    async with pool.acquire() as conn:
        ids = await _seed_journals(conn, sealer)
        jid = ids["old_role"]

    class FakeHS:
        def handler(self, req: httpx.Request) -> httpx.Response:
            if req.method == "POST" and req.url.path.endswith("/memories/recall"):
                return httpx.Response(200, json={"results": [
                    {
                        "type": "world",
                        "text": "用户想做会呼吸的角色",
                        "document_id": f"journal:{jid}",
                        "occurred_start": "2021-09-01T12:00:00+09:00",
                    },
                    {
                        "type": "observation",
                        "text": "用户渴望用造物代替陪伴",
                        "document_id": None,
                    },
                ]})
            return httpx.Response(404, json={"detail": "no"})

    settings = settings.model_copy(update={"insight_url": "http://insight.test", "insight_bank": "alife"})
    transport = httpx.MockTransport(FakeHS().handler)
    async with pool.acquire() as conn:
        sem = await life_recall.search_journals_semantic(
            conn, sealer, settings, "角色", limit=5, transport=transport,
        )

    assert sem["ok"]
    primary = [h for h in sem["hits"] if h["ref"] == f"journal:{jid}"]
    assert primary and primary[0]["trust"] == "user_confirmed"
    assert primary[0]["verify"]["via"] == "hindsight_then_postgres"
    obs = [h for h in sem["hits"] if h.get("kind") == "observation"]
    assert obs and obs[0]["uncertain"] is True
    assert obs[0]["trust"] == "nijika_hypothesis"
    assert obs[0]["completeness"] == "missing_source"


@pytest.mark.asyncio(loop_scope="session")
async def test_semantic_unavailable_degrades_to_keyword(pool, sealer, settings, monkeypatch):
    async with pool.acquire() as conn:
        ids = await _seed_journals(conn, sealer)

    async def boom(*_a, **_k):
        from hakoniwa.insight import InsightError
        raise InsightError("思考层连不上：ConnectError")

    monkeypatch.setattr("hakoniwa.insight.recall", boom)
    settings = settings.model_copy(update={"insight_url": "http://insight.test", "insight_bank": "alife"})
    async with pool.acquire() as conn:
        out = await life_recall.recall_journals(
            conn, sealer, "虚拟世界", settings=settings, use_semantic=True, limit=5,
        )
    assert out["ok"]
    assert out["semantic"]["degraded"] or out["semantic"]["ok"] is False
    assert any(h["ref"] == f"journal:{ids['old_role']}" for h in out["hits"])


@pytest.mark.asyncio(loop_scope="session")
async def test_sense_distill_recall_uses_cross_year(pool, sealer):
    async with pool.acquire() as conn:
        ids = await _seed_journals(conn, sealer)
        out = await sense_distill.recall(
            conn, sealer, query="虚拟世界", domains=["journal"], use_semantic=False, limit=5,
        )
    assert out["hit_count"] >= 1
    assert any(h["ref"] == f"journal:{ids['old_role']}" for h in out["hits"])
    assert "id" in out["hits"][0] and "uncertain" in out["hits"][0]


@pytest.mark.asyncio(loop_scope="session")
async def test_nijika_recall_op_passes_date_window(pool, sealer, settings):
    from hakoniwa import nijika_mcp

    async with pool.acquire() as conn:
        ids = await _seed_journals(conn, sealer)
    st = SimpleNamespace(
        pool=pool, sealer=sealer, settings=settings,
        brain=SimpleNamespace(today_fn=lambda: date(2026, 11, 14), now_fn=lambda: datetime.now(timezone.utc), settings=settings),
    )
    who = Principal(
        kind="key", name="nijika-home",
        scopes=frozenset({"read", "write", "sealed", "mail", "nijika"}), via="test",
    )
    out = await nijika_mcp.nijika_recall_op(
        st, who, query="煤炉", domains=["journal"], from_day="2020-01-01", to_day="2020-12-31",
        use_semantic=False, limit=5,
    )
    assert any(h["ref"] == f"journal:{ids['old_shop']}" for h in out["hits"])


def test_chunk_transcript_offsets():
    body = ("甲：开场寒暄。\n\n" + ("讨论项目进度。" * 40) + "\n\n乙：合成测例关键词里程碑会议结论。\n\n" + ("尾声。" * 20))
    chunks = life_recall.chunk_transcript(body, size=200, overlap=40)
    assert chunks
    assert chunks[0]["start"] == 0
    assert all(c["end"] > c["start"] for c in chunks)
    assert any("里程碑会议" in c["text"] for c in chunks)


@pytest.mark.asyncio(loop_scope="session")
async def test_recording_older_than_14_days(pool, sealer):
    """合成一场 30 天前的会议：旧 14 天窗口会漏，新检索应命中并带分段。"""
    from datetime import timedelta
    old_day = date(2026, 11, 14) - timedelta(days=30)
    start = datetime(old_day.year, old_day.month, old_day.day, 10, 0, tzinfo=timezone.utc)
    end = start + timedelta(minutes=25)
    long_body = ("旁白。" * 50) + "合成测例：里程碑会议讨论了发布节奏与验收标准。" + ("补充。" * 80)
    cid = "test-rec-old-milestone"
    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO day_recordings(client_id, device, started_at, ended_at, on_date, lang, transcript, created_by)
               VALUES ($1, 'test', $2, $3, $4, 'zh', $5, 'test')
               ON CONFLICT (client_id) DO UPDATE SET transcript=EXCLUDED.transcript, on_date=EXCLUDED.on_date""",
            cid, start, end, old_day, sealer.seal(long_body),
        )
        out = await life_recall.recall_recordings(conn, sealer, "里程碑会议", limit=5)
        seg = await life_recall.get_recording_segment(conn, sealer, client_id=cid, start=0, end=120)
    assert out["ok"] and out["hit_count"] >= 1
    hit = out["hits"][0]
    assert hit["domain"] == "recording"
    assert hit["on_date"] == old_day.isoformat()
    assert "#seg=" in hit["ref"]
    assert hit["trust"] == "source_extracted"
    assert "start" in hit["verify"] and "end" in hit["verify"]
    assert hit["completeness"] in ("full", "truncated")
    assert seg["ok"] and seg["completeness"] in ("full", "truncated")
    # 明确缺失不伪造
    async with pool.acquire() as conn:
        miss = await life_recall.get_recording_segment(conn, sealer, client_id="no-such-rec")
    assert miss["ok"] is False and miss.get("completeness") == "missing_source"


def test_recording_content_terms_drop_channel_words():
    assert life_recall.recording_content_terms("饭耳那段语音在说什么") == []
    assert life_recall.recording_content_terms("上次饭耳里我们聊壁纸的时候你怎么说的") == ["壁纸"]
    assert life_recall.recording_content_terms("饭耳里有没有提到壁纸") == ["壁纸"]
    assert "现在" in life_recall.recording_content_terms("录音里有没有提到现在的安排")
    assert "存在" in "".join(life_recall.recording_content_terms("有没有提到文件还存在"))
    terms = life_recall.recording_content_terms("上次里程碑会议验收探针我们怎么说的")
    assert any("里程碑会议" in t for t in terms)


@pytest.mark.asyncio(loop_scope="session")
async def test_recording_natural_question_hits_transcript_not_channel_word(pool, sealer):
    """自然问句不该拿「饭耳/语音」去对转写；正文里的事才算命中。没有主题词时返回该窗口里较新的一段。"""
    from datetime import timedelta
    day = date(2024, 4, 2)
    start = datetime(2024, 4, 2, 9, 0, tzinfo=timezone.utc)
    end = start + timedelta(minutes=8)
    other_day = date(2024, 4, 1)
    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO day_recordings(client_id, device, started_at, ended_at, on_date, lang, transcript, created_by)
               VALUES ($1, '饭耳', $2, $3, $4, 'zh', $5, 'test')
               ON CONFLICT (client_id) DO UPDATE SET transcript=EXCLUDED.transcript, on_date=EXCLUDED.on_date""",
            "test-rec-wallpaper", start, end, day,
            sealer.seal("合成：把壁纸换成晴窗那一套，下午再听一会儿。"),
        )
        await conn.execute(
            """INSERT INTO day_recordings(client_id, device, started_at, ended_at, on_date, lang, transcript, created_by)
               VALUES ($1, '饭耳', $2, $3, $4, 'zh', $5, 'test')
               ON CONFLICT (client_id) DO UPDATE SET transcript=EXCLUDED.transcript, on_date=EXCLUDED.on_date""",
            "test-rec-older-note", start - timedelta(days=1), end - timedelta(days=1), other_day,
            sealer.seal("合成：这段只谈日程，不提壁纸。"),
        )
        topical = await life_recall.recall_recordings(
            conn, sealer, "上次饭耳里我们聊壁纸的时候你怎么说的",
            from_day="2024-04-01", to_day="2024-04-02", limit=4,
        )
        recent = await life_recall.recall_recordings(
            conn, sealer, "饭耳那段语音在说什么",
            from_day="2024-04-01", to_day="2024-04-02", limit=2,
        )
        miss = await life_recall.recall_recordings(
            conn, sealer, "绝对不存在的唯一词XYZ123",
            from_day="2024-04-01", to_day="2024-04-02", limit=4,
        )
    assert topical["hit_count"] >= 1
    assert topical["hits"][0]["ref"].startswith("recording:test-rec-wallpaper")
    assert topical["hits"][0]["match"] == "keyword"
    assert "壁纸" in topical["hits"][0]["excerpt"]
    assert recent["hit_count"] >= 1
    assert recent["hits"][0]["match"] == "recent"
    assert recent["hits"][0]["ref"].startswith("recording:test-rec-wallpaper")
    assert miss["hit_count"] == 0


@pytest.mark.asyncio(loop_scope="session")
async def test_recording_empty_corpus_not_fake_hit(pool, sealer):
    async with pool.acquire() as conn:
        out = await life_recall.recall_recordings(
            conn, sealer, "绝对不存在的唯一词XYZ123", from_day="2019-01-01", to_day="2019-01-02", limit=5,
        )
    assert out["ok"]
    assert out["hit_count"] == 0
    assert out.get("empty_corpus") in (True, False)  # 窗口内可能无行
