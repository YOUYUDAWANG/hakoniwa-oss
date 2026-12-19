"""2026-11-26 记忆与存储统一架构治本（阶段 2：H1 原生 pgvector 叙事检索与周综合）回归测试。"""

from __future__ import annotations

import json
import math
from datetime import date

import httpx
import pytest

from hakoniwa import domains, insight, life_recall, native_memory
from hakoniwa.seal import Sealer, new_key


def _fake_embed_vec(text: str) -> list[float]:
    """确定性 768 维测试向量：按关键词分桶，确保语义相近文本余弦相似度高。"""
    vec = [0.001] * native_memory.EMBED_DIM
    buckets = {
        0: ("论文", "导师", "及川", "早稻田", "研究"),
        1: ("京都", "旅行", "初雪", "寺庙"),
        2: ("煤炉", "卡牌", "eBay", "发货", "库存"),
        3: ("音乐", "吉他", "鼓手", "下北泽", "演出"),
    }
    for idx, words in buckets.items():
        if any(w in text for w in words):
            vec[idx] = 1.0
    norm = math.sqrt(sum(x * x for x in vec))
    return [x / norm for x in vec]


def _embed_transport() -> httpx.MockTransport:
    def handler(req: httpx.Request) -> httpx.Response:
        assert req.url.path.endswith("/embed")
        inputs = json.loads(req.content)["inputs"]
        return httpx.Response(200, json=[_fake_embed_vec(t) for t in inputs])
    return httpx.MockTransport(handler)


@pytest.mark.asyncio(loop_scope="session")
async def test_native_pgvector_sync_fk_cascade_and_journal_recall(pool, clean, settings):
    sealer = Sealer(new_key())
    s = settings.model_copy(update={"insight_backend": "native", "insight_url": "", "embed_url": "http://gpu.test/jina-zh"})
    tr = _embed_transport()

    async with pool.acquire() as c:
        j1 = await domains.create(c, domains.get_collection("journal"), {"on_date": "2022-01-10", "mood": 4, "body": "冬天在京都看到了初雪，走在寺庙石阶上很安静"}, sealer, "owner", "web")
        j2 = await domains.create(c, domains.get_collection("journal"), {"on_date": "2025-11-20", "mood": 3, "body": "下午去早稻田找及川导师讨论毕业论文后续方向"}, sealer, "owner", "web")
        c1 = await domains.create(c, domains.get_collection("conclusions"), {"on_date": "2025-10-01", "domain": "钱", "title": "煤炉与eBay库存联动", "body": "有库存的卡牌合并购后应自动恢复上架"}, sealer, "owner", "web")

    r1 = await native_memory.sync_embeddings(pool, sealer, s, transport=tr)
    assert r1["ok"] and r1["embedded"] == 3
    # 未修改再同步：0 次重嵌
    r2 = await native_memory.sync_embeddings(pool, sealer, s, transport=tr)
    assert r2["ok"] and r2["embedded"] == 0

    # 通过 life_recall 走 native pgvector 语义召回日记
    async with pool.acquire() as c:
        sem = await life_recall.search_journals_semantic(c, sealer, s, "京都初雪旅行", limit=3, transport=tr)
    assert sem["ok"] and not sem["degraded"]
    assert sem["hits"][0]["ref"] == f"journal:{j1['id']}"
    assert sem["hits"][0]["verify"]["via"] == "pgvector_then_postgres"

    # 通过 insight.recall 走全叙事召回（含 conclusion）
    all_hit = await insight.recall(s, "eBay卡牌发货", limit=3, transport=tr, pool=pool, sealer=sealer)
    assert any(x["source"] == f"conclusion:{c1['id']}" for x in all_hit["results"])

    # 删除日记原件 → journal_embeddings 通过真实外键自动级联删除！
    async with pool.acquire() as c:
        await c.execute("DELETE FROM journal WHERE id=$1", j1["id"])
        assert await c.fetchval("SELECT count(*) FROM journal_embeddings WHERE journal_id=$1", j1["id"]) == 0
        assert await c.fetchval("SELECT count(*) FROM journal_embeddings WHERE journal_id=$1", j2["id"]) == 1


@pytest.mark.asyncio(loop_scope="session")
async def test_native_year_summaries_cache_and_weekly_brief_respects_corrections(pool, clean, settings):
    sealer = Sealer(new_key())
    s = settings.model_copy(update={"insight_backend": "native", "insight_url": ""})
    async with pool.acquire() as c:
        await domains.create(c, domains.get_collection("journal"), {"on_date": "2021-05-04", "body": "那年很迷茫但还是想亲手做美的东西"}, sealer, "owner", "web")
        await domains.create(c, domains.get_collection("journal"), {"on_date": "2026-11-25", "body": "把箱庭和年轮架构理顺了"}, sealer, "owner", "web")
        await c.execute(
            "INSERT INTO portrait_items(facet, text, quotes, status, seen_at, created_on) VALUES "
            "('want', $1, $2, 'confirmed', '2026-11-20', '2026-11-20'), "
            "('drive', $3, $4, 'dropped', '2026-11-20', '2026-11-20')",
            sealer.seal("希望万物自动化"), sealer.seal("[]"),
            sealer.seal("不应该再被提及的旧误解"), sealer.seal("[]"),
        )

    calls: list[tuple[str, str]] = []

    async def _fake_ask(purpose: str, sys_p: str, usr_p: str) -> str:
        calls.append((purpose, usr_p))
        if purpose == "native_memory.year_summary":
            return "年度摘要正文（2021-05-04：想亲手做美的东西）"
        return "综合速写正文：你希望万物自动化，并持续把箱庭和年轮打磨顺手。"

    ys1 = await native_memory.ensure_year_summaries(pool, sealer, _fake_ask, today_d=date(2026, 11, 26))
    assert ys1["updated"] == [2021, 2026]
    # 再次运行：指纹未变，0 次调用模型
    ys2 = await native_memory.ensure_year_summaries(pool, sealer, _fake_ask, today_d=date(2026, 11, 26))
    assert ys2["updated"] == [] and len(calls) == 2

    br1 = await native_memory.synthesize(pool, sealer, None, _fake_ask, native_memory.BRIEF_ID, today_d=date(2026, 11, 26))
    assert br1["ok"] and br1["chars"] > 10
    # 确认综合输入携带了「用户拒记」护栏且加密存库
    synth_prompt = calls[-1][1]
    assert "用户拒记" in synth_prompt and "不应该再被提及的旧误解" in synth_prompt
    async with pool.acquire() as c:
        sealed_val = await c.fetchval("SELECT content_sealed FROM native_insights WHERE id='brief'")
        assert sealed_val.startswith("enc:v1:")

    # 7 天内再次综合跳过不重调
    br2 = await native_memory.synthesize(pool, sealer, None, _fake_ask, native_memory.BRIEF_ID, today_d=date(2026, 11, 26))
    assert br2.get("skipped") == "fresh_or_unchanged"

    # 通过 insight.brief / insight.models 在纯 native 模式下零 Hindsight HTTP 读回
    assert "希望万物自动化" in (await insight.brief(s, pool=pool, sealer=sealer))
    # 按需读取 6 题之一（首次自动生成并缓存），目录和单条都带 updated_at/ready 供前端展示真实状态
    m_main = await insight.models(s, "mainline", pool=pool, sealer=sealer, ask=_fake_ask, today_d=date(2026, 11, 26))
    assert m_main["id"] == "mainline" and "综合速写正文" in m_main["content"]
    assert m_main["ready"] is True and m_main["updated_at"] == m_main["refreshed_at"] and m_main["updated_at"] is not None
    listing = await insight.models(s, pool=pool, sealer=sealer)
    by_id = {x["id"]: x for x in listing["models"]}
    assert by_id["mainline"]["ready"] is True and by_id["mainline"]["updated_at"] is not None
    assert by_id["patterns"]["ready"] is False and by_id["patterns"]["updated_at"] is None


@pytest.mark.asyncio(loop_scope="session")
async def test_brief_read_observes_replacement_and_removal_from_other_writer(pool, clean):
    sealer = Sealer(new_key())
    async with pool.acquire() as conn:
        await conn.execute("INSERT INTO native_insights(id,kind,name,content_sealed) VALUES ('brief','brief','速写',$1)", sealer.seal("初稿"))
        assert await native_memory.read_brief(pool, sealer) == "初稿"
        await conn.execute("UPDATE native_insights SET content_sealed=$1 WHERE id='brief'", sealer.seal("改口后的速写"))
        assert await native_memory.read_brief(pool, sealer) == "改口后的速写"
        assert await native_memory.read_brief(pool, Sealer(new_key())) == ""
        await conn.execute("DELETE FROM native_insights WHERE id='brief'")
        assert await native_memory.read_brief(pool, sealer) == ""


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("verdict", ["correct", "drop"])
async def test_late_synthesis_cannot_restore_vetoed_preferences(pool, clean, settings, verdict):
    """Two real writers: the owner changes their mind while a weekly brief is in flight."""
    from hakoniwa import portrait
    today = date(2026, 12, 12)
    s = settings.model_copy(update={"insight_backend": "native", "insight_url": ""})
    sealer = Sealer(new_key())
    old, new = "我想要每天练三个小时陶笛", "只偶尔听陶笛，不打算练"
    async with pool.acquire() as c:
        pid = await c.fetchval(
            """INSERT INTO portrait_items(facet, text, quotes, status, seen_at, created_on)
               VALUES ('want', $1, $2, 'confirmed', $3, $3) RETURNING id""",
            sealer.seal(old), sealer.seal("[]"), today,
        )

    async def before(*args):
        assert old in args[-1]
        return old

    async def after(*args):
        assert ("用户已纠正" if verdict == "correct" else "用户拒记") in args[-1]
        assert "上一版正文" not in args[-1]
        return new if verdict == "correct" else "尚不确定"

    async def unexpected(*args):
        pytest.fail("失效不应绕过七天刷新上限")

    async def late(*args):
        assert old in args[-1]
        async with pool.acquire() as c:
            await portrait.decide(c, sealer, pid, verdict, new if verdict == "correct" else "", today, "owner")
            await c.execute("""INSERT INTO butler_runs(job, trigger, input, status)
                               VALUES ('ask', 'owner', $1, 'done')""", sealer.seal("想找一本植物图鉴"))
        # Existing cached analyses must cease to represent current preferences immediately.
        assert await insight.brief(s, pool=pool, sealer=sealer) == ""
        stale = await insight.models(s, "desire", pool=pool, sealer=sealer, ask=unexpected)
        assert stale["stale"] and not stale["ready"] and not stale["content"]
        assert not next(m for m in (await insight.models(s, pool=pool, sealer=sealer))["models"]
                        if m["id"] == "desire")["ready"]
        # A newer synthesis finishes first. The old job must not overwrite it.
        await native_memory.synthesize(pool, sealer, None, after, "brief", today_d=today, force=True)
        return old

    for mid in ("brief", "desire"):
        await native_memory.synthesize(pool, sealer, None, before, mid, today_d=today)
    assert old == await insight.brief(s, pool=pool, sealer=sealer)
    result = await native_memory.synthesize(pool, sealer, None, late, "brief", today_d=today, force=True)
    assert result.get("skipped") == "sources_changed"
    assert await insight.brief(s, pool=pool, sealer=sealer) == (new if verdict == "correct" else "尚不确定")


@pytest.mark.asyncio(loop_scope="session")
async def test_first_insight_withdrawn_mid_build_is_not_published_or_retried(pool, clean):
    from hakoniwa import portrait
    today = date(2026, 12, 12)
    sealer = Sealer(new_key())
    async with pool.acquire() as c:
        pid = await c.fetchval(
            """INSERT INTO portrait_items(facet, text, quotes, status, seen_at, created_on)
               VALUES ('drive', $1, $2, 'confirmed', $3, $3) RETURNING id""",
            sealer.seal("被要求每天交练习记录才有动力"), sealer.seal("[]"), today,
        )
        # Long archives cannot evict a later veto from a fresh synthesis.
        await c.execute("INSERT INTO native_insights(id, kind, name, content_sealed) VALUES ('archive','year_summary','早年',$1)",
                        sealer.seal("往年材料" * 8200))

    async def late(*args):
        async with pool.acquire() as c:
            await portrait.decide(c, sealer, pid, "drop", "", today, "owner")
        return "每天催练"

    empty = await native_memory.read_models(pool, sealer, "patterns", ask=late, today_d=today)
    assert empty["stale"] and not empty["ready"] and not empty["content"]
    async with pool.acquire() as c:
        assert not await c.fetchval("SELECT EXISTS(SELECT 1 FROM native_insights WHERE id='patterns')")

    async def current(*args):
        assert "用户拒记" in args[-1] and "被要求每天交练习记录才有动力" in args[-1]
        return "暂无依据"

    refreshed = await native_memory.read_models(pool, sealer, "patterns", ask=current, today_d=today)
    assert refreshed["ready"] and refreshed["content"] == "暂无依据"
