"""L0–L3 跨语言与语义记忆检索、物理级即时失效、共享向量隔离与毫秒级断联退回单元测试。"""

from __future__ import annotations

import asyncio
from datetime import timedelta
import json
import time
from typing import Any

import httpx
import pytest

from hakoniwa import chat_main, clock, cognition_recent, cognition_retrieval as cr, context_builder as cb, life_recall, portrait, sense_distill
from hakoniwa.config import Settings
from hakoniwa.seal import Sealer


@pytest.fixture
def sealer(settings):
    cr.reset_rag_cooldowns()
    return Sealer(settings.seal_key.get_secret_value())


def _mock_rag_transport(
    vectors_by_sub: dict[str, list[float]],
    rerank_by_sub: dict[str, float],
    *,
    call_counter: dict[str, int] | None = None,
) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        if call_counter is not None:
            call_counter["http_calls"] = call_counter.get("http_calls", 0) + 1
        body = json.loads(request.content.decode("utf-8"))
        if request.url.path.endswith("/embeddings"):
            inputs = body["input"]
            data = []
            for idx, text in enumerate(inputs):
                vec = [0.0, 0.0, 0.0, 1.0]
                for sub, cand in vectors_by_sub.items():
                    if sub in text:
                        vec = cand
                        break
                data.append({"object": "embedding", "index": idx, "embedding": vec})
            return httpx.Response(200, json={"object": "list", "data": data, "usage": {"prompt_tokens": 12, "total_tokens": 12}})
        if request.url.path.endswith("/rerank"):
            docs = body["documents"]
            q = body["query"]
            results = []
            for idx, doc in enumerate(docs):
                sc = 0.001
                for sub, val in rerank_by_sub.items():
                    if sub in f"{q} || {doc}":
                        sc = val
                        break
                results.append({"index": idx, "relevance_score": sc})
            results.sort(key=lambda x: x["relevance_score"], reverse=True)
            return httpx.Response(200, json={"results": results, "meta": {"tokens": {"input_tokens": 48}}})
        return httpx.Response(404)

    return httpx.MockTransport(handler)


def test_l0_single_char_compound_and_pronoun_oov_and_msm():
    toks_flute = cr.portrait_query_terms("我吹箫前先干啥？内膛擦啥油？")
    assert "吹箫" in toks_flute

    toks_juci = cr.portrait_query_terms("我锔瓷用啥钉？")
    assert "锔瓷" in toks_juci
    assert "我锔" not in toks_juci and "瓷用" not in toks_juci

    toks_safe = cr.portrait_query_terms("地下室除湿机的排水软管接在哪里比较稳妥？")
    assert "接在" not in toks_safe and "除湿机" in toks_safe

    toks_eng = cr.portrait_query_terms("What is the procedure to clean limescale from my electric kettle?")
    for stop in ("what", "the", "from", "my"):
        assert stop not in toks_eng
    assert "limescale" in toks_eng and "kettle" in toks_eng


def test_lightweight_gatekeeper_decisions():
    ok, reason = cr.gate_decision("摄氏三十五度换算成华氏度是多少？", [], has_semantic_backend=True)
    assert ok is False and reason == "skip_pure_calculation"
    ok, reason = cr.gate_decision("帮我口算一下 38 乘以 25 等于多少？", [], has_semantic_backend=True)
    assert ok is False and reason == "skip_pure_calculation"
    ok, reason = cr.gate_decision("Based on my coral tank salinity rule, 20 * 35 = ?", [], has_semantic_backend=True)
    assert ok is True
    ok, reason = cr.gate_decision("早安！", [], has_semantic_backend=True)
    assert ok is False and reason == "skip_trivial_ack"
    ok, reason = cr.gate_decision("随便聊聊", [], context={"scope": "work"}, has_semantic_backend=True)
    assert ok is False and reason == "blocked_restricted_scope"
    ok, reason = cr.gate_decision("家里紫砂西施壶泡什么茶", [(3.2, {"紫砂", "西施壶"}, {"id": 1})], has_semantic_backend=True)
    assert ok is False and reason == "satisfied_by_l0_strong_lexical"
    ok, reason = cr.gate_decision("今夜サンゴ水槽の水換えをするんだけど", [], has_semantic_backend=True)
    assert ok is True and reason == "escalate_cross_lingual"
    ok, reason = cr.gate_decision("航班下降左边耳朵发闷怎么办", [], has_semantic_backend=True)
    assert ok is True and reason == "escalate_zero_or_weak_l0"


@pytest.mark.asyncio(loop_scope="session")
async def test_instant_trigger_invalidation_and_zero_decrypt_steady_sync(pool, clean, sealer):
    today = clock.today()
    async with pool.acquire() as conn:
        await cb.set_mode(conn, "inject")
        tid = await chat_main.ensure_main_thread(conn, sealer)

        async def seed(text: str, *, facet: str = "want", status: str = "confirmed", share: bool = False, days_ago: int = 0) -> int:
            return int(await conn.fetchval(
                """INSERT INTO portrait_items(facet, text, quotes, status, share, seen_at, created_on)
                   VALUES ($1, $2, $3, $4, $5, $6, $6) RETURNING id""",
                facet, sealer.seal(text), sealer.seal(json.dumps([{"quote": text, "kind": "said", "date": today.isoformat()}], ensure_ascii=False)),
                status, share, today - timedelta(days=days_ago),
            ))

        p_live = await seed("海水珊瑚缸换水盐度严格调在千分之三十五", share=True)
        p_drop = await seed("五一假期去冲绳座间味岛考自由潜", status="dropped")
        p_prop = await seed("客厅沙发打算换成焦糖色油蜡皮", status="proposed")
        p_exp = await seed("本周急着续费测试服证书", facet="focus", days_ago=30)
        p_old = await seed("意式咖啡机除垢用白醋冲洗", share=True)

        calls = {"http_calls": 0}
        transport = _mock_rag_transport(
            vectors_by_sub={
                "海水珊瑚缸": [1.0, 0.0, 0.0, 0.0],
                "サンゴ水槽": [0.99, 0.05, 0.0, 0.0],
                "座间味岛": [0.0, 1.0, 0.0, 0.0],
                "白醋": [0.0, 0.0, 1.0, 0.0],
                "氨基磺酸": [0.0, 0.0, 0.8, 0.2],
            },
            rerank_by_sub={"サンゴ水槽": 0.96, "座间味岛": 0.99},
            call_counter=calls,
        )
        cfg = Settings(
            rag_embed_url="http://mock-rag.local/v1",
            rag_embed_model="mock-qwen3",
            rag_rerank_url="http://mock-rag.local/v1/rerank",
            rag_strategy="tiered",
        )
        # 1. 新库免手动 sync：主角色与次角色首次检索均自动增量建向量
        ja_hits, m_ja = await cr.retrieve_turn_portraits(
            conn, sealer, "今夜サンゴ水槽の水換えをするんだけど",
            context={"chat_thread_id": tid, "main_thread": True}, settings=cfg, transport=transport,
        )
        assert [x["ref"] for x in ja_hits] == [f"portrait:{p_live}"]
        assert m_ja.triggered_l1 is True

        sh_hits, _ = await cr.retrieve_turn_portraits(
            conn, sealer, "今夜サンゴ水槽の水換えをするんだけど",
            settings=cfg, require_shared=True, transport=transport,
        )
        assert [x["ref"] for x in sh_hits] == [f"portrait:{p_live}"]

        # 2. 验证稳态二次 sync 零次 AES-GCM 重复解密
        open_calls = 0
        orig_open = sealer.open

        def counting_open(token: str) -> str:
            nonlocal open_calls
            open_calls += 1
            return orig_open(token)

        sealer.open = counting_open  # type: ignore[method-assign]
        try:
            steady = await cr.sync_portrait_embeddings(
                conn, sealer, embed_url=cfg.rag_embed_url, model=cfg.rag_embed_model, transport=transport,
            )
            assert steady["embedded"] == 0 and open_calls == 0
        finally:
            sealer.open = orig_open  # type: ignore[method-assign]

        # 3. 验证行级触发器：取消共享 set_share(False) 当场即时删除 ::shared 向量（无需等下次 sync）
        await portrait.set_share(conn, sealer, p_live, False)
        assert await conn.fetchval(
            "SELECT count(*) FROM portrait_embeddings WHERE portrait_id = $1 AND model = $2",
            p_live, cr.shared_model_key(cfg.rag_embed_model),
        ) == 0
        assert await conn.fetchval(
            "SELECT count(*) FROM portrait_embeddings WHERE portrait_id = $1 AND model = $2",
            p_live, cfg.rag_embed_model,
        ) == 1
        assert (await cr.retrieve_turn_portraits(
            conn, sealer, "今夜サンゴ水槽の水換えをするんだけど",
            settings=cfg, require_shared=True, auto_sync=False, transport=transport,
        ))[0] == []

        # 4. 验证行级触发器：correct 与 drop 当场在同一事务内清除旧派生向量
        corr = await portrait.decide(conn, sealer, p_old, "correct", "意式咖啡机除垢改用氨基磺酸粉", today, "owner")
        p_new = int(corr["replaced_by"])
        assert await conn.fetchval("SELECT count(*) FROM portrait_embeddings WHERE portrait_id = $1", p_old) == 0

        await portrait.decide(conn, sealer, p_live, "drop", "", today, "owner")
        assert await conn.fetchval("SELECT count(*) FROM portrait_embeddings WHERE portrait_id = $1", p_live) == 0

        # 5. 破坏性反例：强制往派生表手工塞入 dropped / proposed / expired 及陈旧 content_hash 满分向量，auto_sync=False 仍 0 泄漏
        for bad_id in (p_drop, p_prop, p_exp, p_new):
            await conn.execute(
                "INSERT INTO portrait_embeddings(portrait_id, model, content_hash, embedding) VALUES ($1, $2, 'tampered_hash', '[0,1,0,0]'::vector) ON CONFLICT (portrait_id, model) DO UPDATE SET content_hash='tampered_hash'",
                bad_id, cfg.rag_embed_model,
            )
        revoked_hits, _ = await cr.retrieve_turn_portraits(
            conn, sealer, "五一去座间味岛考自由潜按之前定的吗？",
            context={"chat_thread_id": tid, "main_thread": True}, settings=cfg, auto_sync=False, transport=transport,
        )
        assert revoked_hits == []


@pytest.mark.asyncio(loop_scope="session")
async def test_shared_vector_physical_isolation_and_sub_millisecond_cooldown_fallback(pool, clean, sealer):
    today = clock.today()
    async with pool.acquire() as conn:
        await cb.set_mode(conn, "inject")
        old_id = int(await conn.fetchval(
            "INSERT INTO portrait_items(facet, text, quotes, status, share, seen_at, created_on) VALUES ('want', $1, $2, 'confirmed', FALSE, $3, $3) RETURNING id",
            sealer.seal("拼模型曾用氰基丙烯酸酯快干胶熏白透明件"), sealer.seal("[]"), today,
        ))
        corr = await portrait.decide(conn, sealer, old_id, "correct", "拼木质立体拼图固定用白乳胶点涂榫头", today, "owner")
        shared_id = int(corr["replaced_by"])
        await conn.execute(
            "UPDATE portrait_items SET share = TRUE, quotes = $2 WHERE id = $1",
            shared_id,
            sealer.seal(json.dumps([{"quote": "银行保管箱暗格编号是青铜七十三号", "kind": "said", "date": today.isoformat()}], ensure_ascii=False)),
        )

        transport = _mock_rag_transport(
            vectors_by_sub={
                "氰基丙烯酸酯": [1.0, 0.0, 0.0, 0.0],
                "青铜七十三号": [0.0, 1.0, 0.0, 0.0],
                "木质立体拼图": [0.0, 0.0, 1.0, 0.0],
                "木製立体パズル": [0.0, 0.0, 0.99, 0.05],
            },
            rerank_by_sub={"氰基丙烯酸酯": 0.99, "青铜七十三号": 0.99, "木製立体パズル": 0.96},
        )
        cfg = Settings(
            rag_embed_url="http://mock-rag.local/v1/embeddings",
            rag_embed_model="mock-qwen3",
            rag_rerank_url="http://mock-rag.local/v1/rerank",
            rag_strategy="tiered",
        )
        owner_hits, _ = await cr.retrieve_turn_portraits(
            conn, sealer, "氰基丙烯酸酯", settings=cfg, require_shared=False, strategy_override="semantic_only", transport=transport,
        )
        assert [h["ref"] for h in owner_hits] == [f"portrait:{shared_id}"]

        for strat in ("semantic_only", "hybrid_rrf", "tiered"):
            for secret_q in ("氰基丙烯酸酯", "青铜七十三号"):
                leaked, _ = await cr.retrieve_turn_portraits(
                    conn, sealer, secret_q, settings=cfg, require_shared=True, strategy_override=strat, transport=transport,
                )
                assert leaked == [], f"leaked private field under {strat} for {secret_q}"

        pub_hits, _ = await cr.retrieve_turn_portraits(
            conn, sealer, "木製立体パズル", settings=cfg, require_shared=True, strategy_override="semantic_only", transport=transport,
        )
        assert [h["ref"] for h in pub_hits] == [f"portrait:{shared_id}"]
        assert "氰基丙烯酸酯" not in pub_hits[0]["excerpt"] and "青铜七十三" not in pub_hits[0]["excerpt"]

        # 断联/超时毫秒级退回与冷却熔断验证
        fail_calls = {"n": 0}

        def failing_handler(request: httpx.Request) -> httpx.Response:
            fail_calls["n"] += 1
            raise httpx.ConnectTimeout("simulated endpoint down")

        down_cfg = Settings(
            rag_embed_url="http://dead-rag.local:7996/v1/embeddings",
            rag_strategy="tiered",
            rag_query_timeout=0.15,
            rag_cooldown_seconds=15.0,
        )
        # 首次故障退回 L0（中文词法命中仍保留，不阻塞主对话）
        fb1, m1 = await cr.retrieve_turn_portraits(
            conn, sealer, "拼图用什么胶？", settings=down_cfg, transport=httpx.MockTransport(failing_handler),
        )
        assert [h["ref"] for h in fb1] == [f"portrait:{shared_id}"]
        assert m1.degraded.startswith("l1_fallback:")
        assert fail_calls["n"] == 1

        # 冷却期内二次调用 <5ms 直返 L0，零外部网络探测
        fb2, m2 = await cr.retrieve_turn_portraits(
            conn, sealer, "パズルを組み立てる", settings=down_cfg, transport=httpx.MockTransport(failing_handler),
        )
        assert fb2 == [] and m2.degraded == "l1_cooldown_fallback"
        assert m2.total_ms < 25.0 and fail_calls["n"] == 1
        cr.reset_rag_cooldowns()


@pytest.mark.asyncio(loop_scope="session")
async def test_l2_l3_journal_trigger_and_honest_complete_note(pool, clean, sealer, settings):
    from pathlib import Path
    from types import SimpleNamespace
    import asyncpg as _apg
    from hakoniwa import nijika_mcp
    from hakoniwa.auth import Principal

    today = clock.today()
    async with pool.acquire() as conn:
        tid = await chat_main.ensure_main_thread(conn, sealer)
        await cb.set_mode(conn, "inject")
        pid = int(await conn.fetchval(
            "INSERT INTO portrait_items(facet, text, quotes, status, share, seen_at, created_on) VALUES ('want', $1, $2, 'confirmed', FALSE, $3, $3) RETURNING id",
            sealer.seal("朱泥西施紫砂壶只泡凤凰单丛"), sealer.seal("[]"), today,
        ))
        jid = int(await conn.fetchval(
            "INSERT INTO journal(on_date, mood, body, tags, created_by) VALUES ($1, 5, $2, '京都', 'owner') RETURNING id",
            today - timedelta(days=400), sealer.seal("京都下鸭神社古书市淘到植物图谱"),
        ))

        ctx_l0 = {"chat_thread_id": tid, "main_thread": True}
        items_l0 = await cb.current_main_portrait(conn, sealer, ctx_l0, "家里那把紫砂西施壶只泡什么茶")
        assert [x["ref"] for x in items_l0] == [f"portrait:{pid}"]
        assert "note" not in ctx_l0.get("memory_pack", {})

        transport = _mock_rag_transport(
            vectors_by_sub={"凤凰单丛": [1.0, 0.0, 0.0, 0.0], "急須でお茶": [0.99, 0.05, 0.0, 0.0], "植物图谱": [0.0, 1.0, 0.0, 0.0], "下鴨神社": [0.0, 0.99, 0.05, 0.0]},
            rerank_by_sub={"急須でお茶": 0.95, "下鴨神社": 0.97},
        )
        cfg_l1 = Settings(
            rag_embed_url="http://mock-rag.local/v1/embeddings",
            rag_embed_model="mock-qwen3",
            rag_rerank_url="http://mock-rag.local/v1/rerank",
            rag_strategy="tiered",
        )
        ctx_l1 = {"chat_thread_id": tid, "main_thread": True}
        items_l1 = await cb.current_main_portrait(
            conn, sealer, ctx_l1, "その急須でお茶を淹れるルールは？", settings=cfg_l1, transport=transport,
        )
        assert [x["ref"] for x in items_l1] == [f"portrait:{pid}"]
        assert ctx_l1["memory_pack"]["note"] == cr.PORTRAIT_COMPLETE_NOTE

        # L3 多语言日记自动同步与 journal 更新即时失效触发器
        l3 = await cr.retrieve_l3_long_term(
            conn, sealer, topic_query="下鴨神社の古本市", prior_refs=[f"portrait:{pid}"], settings=cfg_l1, transport=transport,
        )
        assert l3["provenance"]["valid"] == [f"portrait:{pid}"]
        assert [j["ref"] for j in l3["journals"]] == [f"journal:{jid}"]

        await conn.execute("UPDATE journal SET body = $2 WHERE id = $1", jid, sealer.seal("改成鸭川散步"))
        assert await conn.fetchval("SELECT count(*) FROM journal_rag_embeddings WHERE journal_id = $1", jid) == 0

        # 迁移 212 幂等重跑与 lock_timeout 验证
        sql_212 = (Path(__file__).resolve().parents[1] / "hakoniwa/migrations/212_portrait_embeddings.sql").read_text(encoding="utf-8")
        async with conn.transaction():
            await conn.execute(sql_212)

        async with pool.acquire() as locker:
            tx = locker.transaction()
            await tx.start()
            try:
                await locker.execute("LOCK TABLE portrait_items IN ACCESS EXCLUSIVE MODE")
                with pytest.raises(_apg.exceptions.LockNotAvailableError):
                    async with conn.transaction():
                        await conn.execute("SET LOCAL lock_timeout = '150ms'; CREATE TRIGGER trg_test_lock AFTER UPDATE ON portrait_items FOR EACH ROW EXECUTE FUNCTION hakoniwa_invalidate_portrait_embeddings();")
            finally:
                await tx.rollback()

    st = SimpleNamespace(pool=pool, sealer=sealer, settings=settings, nenrin=None)
    unsealed_key = Principal("key", "ext-readonly", frozenset({"read", "nijika"}), via="bearer")
    with pytest.raises(PermissionError):
        await nijika_mcp.nijika_recall_op(st, unsealed_key, query="紫砂壶", domains=["portrait"])

    owner = Principal("owner", "local", frozenset({"read", "write", "sealed", "nijika"}), via="session")
    ok_res = await nijika_mcp.nijika_recall_op(st, owner, query="紫砂壶", domains=["portrait"])
    assert [h["ref"] for h in ok_res["hits"]] == [f"portrait:{pid}"]


class _CountingTransport(httpx.AsyncBaseTransport):
    def __init__(self) -> None:
        self.calls = 0

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.calls += 1
        return httpx.Response(500, json={"error": "should_not_be_called"})


class _HangTransport(httpx.AsyncBaseTransport):
    def __init__(self) -> None:
        self.calls = 0

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.calls += 1
        await asyncio.sleep(30)
        return httpx.Response(200, json={"data": []})


@pytest.mark.asyncio(loop_scope="session")
async def test_retrieval_v2_off_sends_no_embed_or_rerank_http(pool, clean, sealer, monkeypatch):
    """开关关掉时，即使配了向量地址，日记和按需画像检索也不向外发请求。"""
    monkeypatch.setenv("HAKONIWA_COGNITION_RETRIEVAL_V2", "0")
    cr.reset_rag_cooldowns()
    today = clock.today()
    cfg = Settings(
        rag_embed_url="http://v2-off-rag.local/v1",
        rag_embed_model="mock-qwen3",
        rag_rerank_url="http://v2-off-rag.local/v1/rerank",
        rag_strategy="hybrid_rerank",
    )
    transport = _CountingTransport()
    async with pool.acquire() as conn:
        await cb.set_mode(conn, "inject")
        tid = await chat_main.ensure_main_thread(conn, sealer)
        pid = int(await conn.fetchval(
            """INSERT INTO portrait_items(facet, text, quotes, status, share, seen_at, created_on)
               VALUES ('want', $1, $2, 'confirmed', TRUE, $3, $3) RETURNING id""",
            sealer.seal("拼木质立体拼图固定用白乳胶点涂榫头"), sealer.seal("[]"), today,
        ))
        journal = await life_recall.recall_journals(
            conn, sealer, "拼图用什么胶", settings=cfg, transport=transport,
        )
        direct_journal = await cr.recall_journal_multilingual(
            conn, sealer, "拼图用什么胶", settings=cfg, transport=transport,
        )
        portraits = await cr.recall_portrait_domain(
            conn, sealer, "拼图用什么胶", settings=cfg, transport=transport,
        )
        wrapped_terms = cb.portrait_query_terms("拼图用什么胶")
        rows = await conn.fetch(
            """SELECT id, facet, status, share, seen_at, text, prior_text, quotes
               FROM portrait_with_source WHERE id=$1""",
            pid,
        )
        wrapped_rows = cb.select_portrait_rows(rows, sealer, wrapped_terms)
        main_hits = await cb.current_main_portrait(
            conn, sealer, {"chat_thread_id": tid, "main_thread": True}, "拼图用什么胶",
            settings=cfg, transport=transport,
        )
    assert transport.calls == 0
    assert journal["ok"] is True and direct_journal == []
    assert wrapped_rows and any(int(row["id"]) == pid for row, _excerpt in wrapped_rows)
    assert any(hit["ref"] == f"portrait:{pid}" for hit in portraits)
    assert any(hit["ref"] == f"portrait:{pid}" for hit in main_hits)


@pytest.mark.asyncio(loop_scope="session")
async def test_interactive_embed_of_many_texts_does_not_wait_fifteen_seconds(pool, clean, sealer):
    """超过 4 条待嵌入文本时，在线路径仍按短超时熔断，退回本地词法。"""
    cr.reset_rag_cooldowns()
    today = clock.today()
    cfg = Settings(
        rag_embed_url="http://hang-rag.local/v1",
        rag_embed_model="mock-qwen3",
        rag_strategy="hybrid_rrf",
        rag_query_timeout=1.5,
        rag_cooldown_seconds=10.0,
    )
    hang = _HangTransport()
    async with pool.acquire() as conn:
        texts = [
            "拼木质立体拼图固定用白乳胶点涂榫头",
            "书桌左侧抽屉放着备用砂纸",
            "阳台多肉每周只浇一次",
            "耳机盒放在玄关小碟里",
            "雨天出门默认带折叠伞",
        ]
        for text in texts:
            await conn.execute(
                """INSERT INTO portrait_items(facet, text, quotes, status, seen_at, created_on)
                   VALUES ('want', $1, $2, 'confirmed', $3, $3)""",
                sealer.seal(text), sealer.seal("[]"), today,
            )
        started = time.perf_counter()
        hits, metrics = await cr.retrieve_turn_portraits(
            conn, sealer, "拼图用什么胶？", settings=cfg, strategy_override="hybrid_rrf", transport=hang,
        )
        elapsed = time.perf_counter() - started
    assert elapsed < 3.0
    assert hang.calls >= 1
    assert metrics.degraded
    assert any("拼图" in hit["excerpt"] or "白乳胶" in hit["excerpt"] for hit in hits)


@pytest.mark.asyncio(loop_scope="session")
async def test_owner_side_recent_block_does_not_cut_portrait_retrieval(pool, clean, sealer, monkeypatch):
    """本人侧线程开近期块时不写 no_observe，画像检索还在；定时和无线程回合不进侧线程。"""
    monkeypatch.setenv("HAKONIWA_COGNITION_RECENT_BLOCK", "1")
    monkeypatch.setenv("HAKONIWA_COGNITION_RETRIEVAL_V2", "0")
    cr.reset_rag_cooldowns()
    today = clock.today()
    cfg = Settings(rag_embed_url="http://side-rag.local/v1", rag_strategy="hybrid_rerank")
    transport = _CountingTransport()
    async with pool.acquire() as conn:
        side_id = int(await conn.fetchval(
            "INSERT INTO chat_threads(title) VALUES ($1) RETURNING id", sealer.seal("侧线程"),
        ))
        await conn.execute(
            """INSERT INTO portrait_items(facet, text, quotes, status, seen_at, created_on)
               VALUES ('want', $1, $2, 'confirmed', $3, $3)""",
            sealer.seal("拼木质立体拼图固定用白乳胶点涂榫头"), sealer.seal("[]"), today,
        )
        ctx = {"chat_thread_id": side_id, "main_thread": False}
        ctx, lane = await cognition_recent.prepare_recent_lane(conn, ctx, trigger="owner")
        assert lane == "side" and "no_observe" not in ctx
        hits, metrics = await cr.retrieve_turn_portraits(
            conn, sealer, "拼图用什么胶？", context=ctx, settings=cfg, transport=transport,
        )
        sched, sched_lane = await cognition_recent.prepare_recent_lane(
            conn, {"main_thread": False}, trigger="schedule",
        )
        blank, blank_lane = await cognition_recent.prepare_recent_lane(
            conn, {"chat_thread_id": None, "main_thread": False}, trigger="owner",
        )
    assert sched_lane == "off" and not (sched or {}).get("no_observe")
    assert blank_lane == "off" and not (blank or {}).get("no_observe")
    assert cognition_recent.decide_recent_lane(side_id, main_thread=False, trigger="niji-free-time.timer", env={"HAKONIWA_COGNITION_RECENT_BLOCK": "1"}) == "off"
    assert metrics.gate_action != "blocked_restricted_scope"
    assert hits and transport.calls == 0
    isolated = {"scope": "work", "no_observe": True}
    persona_shared = not any(isolated.get(k) for k in ("scope", "chat_scope", "sensitive", "no_observe"))
    owner_shared = not any(ctx.get(k) for k in ("scope", "chat_scope", "sensitive", "no_observe"))
    assert persona_shared is False and owner_shared is True


@pytest.mark.asyncio(loop_scope="session")
async def test_user_chat_additions_follow_retrieval_switch(pool, clean, sealer, monkeypatch):
    """陪伴提示、开放时机挂念和依据展开只在检索开关打开时进入本轮提示。"""
    from hakoniwa import heart

    today = clock.today()
    vent = "今天在实验室真的好累，整个人提不起劲叹气"
    opening = "今晚手头实验还有什么要紧的事我先理理？"
    async with pool.acquire() as conn:
        await cb.set_mode(conn, "inject")
        cid = await heart.add(conn, sealer, origin="self", key="waseda_slide_check", title="早稻田发表胶片终稿核对", why="之前对话提到胶片进度", weight=2.4)
        await conn.execute("UPDATE concerns SET view=$2 WHERE id=$1", cid, sealer.seal("之前提到实验耗时曲线可能没改完是在等服务器跑完数据"))
        await conn.execute(
            """INSERT INTO portrait_items(facet, text, quotes, status, seen_at, created_on)
               VALUES ('focus', $1, $2, 'corrected', $3, $3)""",
            sealer.seal("实验耗时曲线没改完是在等服务器跑完数据"), sealer.seal("[]"), today,
        )

        monkeypatch.setenv("HAKONIWA_COGNITION_RETRIEVAL_V2", "0")
        monkeypatch.setenv("HAKONIWA_COGNITION_COMPACTION_V2", "0")
        monkeypatch.setenv("HAKONIWA_COGNITION_RECENT_BLOCK", "0")
        off_vent = await cb.build_for_user_chat(conn, sealer, user_text=vent, settings=Settings())
        off_open = await cb.build_for_user_chat(conn, sealer, user_text=opening, settings=Settings())
        off_pack = off_open.pack_for_inject() or {}
        off_text = cb.format_memory_pack_block(off_pack)
        assert off_vent.heart_accompany is False
        assert "【陪伴提示】" not in cb.format_memory_pack_block(off_vent.pack_for_inject())
        assert all(item.reason != "timely_open_window" and not item.evidence_refs for item in off_open.items)
        assert "依据=" not in off_text and "反例=" not in off_text and "不确定性=" not in off_text

        monkeypatch.setenv("HAKONIWA_COGNITION_RETRIEVAL_V2", "1")
        on_vent = await cb.build_for_user_chat(conn, sealer, user_text=vent, settings=Settings())
        on_open = await cb.build_for_user_chat(conn, sealer, user_text=opening, settings=Settings())
        on_pack = on_open.pack_for_inject() or {}
        on_text = cb.format_memory_pack_block(on_pack)
        assert on_vent.heart_accompany is False
        assert "【陪伴提示】" not in (cb.format_memory_pack_block(on_vent.pack_for_inject()) or "")
        concerns = [item for item in on_open.items if item.domain == "concern"]
        assert len(concerns) == 1 and concerns[0].reason == "timely_open_window"
        assert concerns[0].evidence_refs and concerns[0].counter_examples and concerns[0].uncertainty_note
        assert "依据=" not in on_text and "反例=" not in on_text and "不确定性=" not in on_text
        assert "你之前的念头，拿不准就直接问他" in on_text and "已有本人纠正或撤回记录" in on_text


@pytest.mark.asyncio(loop_scope="session")
async def test_rerank_hang_times_out_and_triggers_cooldown():
    """重排端点挂起时必须在短超时内熔断并进入 10 秒冷却，不得阻塞整轮检索。"""
    cr.reset_rag_cooldowns()
    hang_url = "http://hang-rerank.local/v1/rerank"
    t0 = time.perf_counter()
    with pytest.raises((TimeoutError, httpx.TimeoutException)):
        await cr.rerank_texts_rag(
            "拼图用什么胶",
            ["白乳胶点涂榫头", "双面胶贴背面"],
            hang_url,
            transport=_HangTransport(),
            timeout=0.5,
            cooldown_seconds=10.0,
        )
    elapsed = time.perf_counter() - t0
    assert elapsed < 2.0
    assert cr.is_endpoint_in_cooldown(hang_url) is True


@pytest.mark.asyncio
async def test_rerank_tei_protocol_uses_texts_and_sigmoid_normalizes_logits():
    """W10 C2：非 /v1/ 的本地 TEI 精排服务只接受 {query, texts} 且返回 raw logit 列表，必须过 sigmoid 归一到 (0,1)。"""
    seen_payloads: list[dict] = []

    def handler(req: httpx.Request) -> httpx.Response:
        assert req.url.path == "/jina-rerank/rerank"
        body = json.loads(req.content.decode("utf-8"))
        seen_payloads.append(body)
        assert "texts" in body and "documents" not in body and "instruction" not in body
        return httpx.Response(200, json=[
            {"index": 1, "score": -0.313},
            {"index": 0, "score": -3.107},
        ])

    url = "http://127.0.0.1:7997/jina-rerank"
    cr._clear_endpoint_cooldown(url)
    res, _ms, toks = await cr.rerank_texts_rag(
        "お茶は何が好き？",
        ["昨天天气不错", "偏好乌龙茶"],
        url,
        transport=httpx.MockTransport(handler),
        timeout=1.5,
    )
    assert len(seen_payloads) == 1
    assert toks == 0
    assert res[0][0] == 1 and 0.40 < res[0][1] < 0.45
    assert res[1][0] == 0 and res[1][1] < 0.06
    assert res[0][1] >= cr.DEFAULT_RERANK_FLOOR and res[1][1] < cr.DEFAULT_RERANK_FLOOR


@pytest.mark.asyncio
async def test_rerank_v1_protocol_keeps_documents_and_relevance_score():
    """OpenAI/Cohere 兼容 /v1/rerank 端点保持 documents + instruction + results[].relevance_score。"""
    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        assert "documents" in body and "texts" not in body and body.get("instruction")
        return httpx.Response(200, json={
            "results": [{"index": 0, "relevance_score": 0.82}],
            "meta": {"tokens": {"input_tokens": 25}},
        })

    url = "http://127.0.0.1:8080/v1/rerank"
    cr._clear_endpoint_cooldown(url)
    res, _ms, toks = await cr.rerank_texts_rag(
        "测试",
        ["文档一"],
        url,
        transport=httpx.MockTransport(handler),
        timeout=1.5,
    )
    assert res == [(0, 0.82)] and toks == 25


@pytest.mark.asyncio(loop_scope="session")
async def test_life_recall_same_backend_skips_duplicate_legacy_embed(pool, clean, settings, monkeypatch):
    """W10 C2：rag_embed_url 与 embed_url 指向同一后端且 C2 检索正常时，不再重复调旧 search_journals_semantic。"""
    from hakoniwa import life_recall

    legacy_calls = 0

    async def _fake_legacy(*args, **kwargs):
        nonlocal legacy_calls
        legacy_calls += 1
        return {"ok": True, "hits": [], "degraded": False}

    async def _fake_ml(*args, **kwargs):
        return [{"ref": "journal:1", "domain": "journal", "excerpt": "乌龙茶", "match": "semantic"}]

    monkeypatch.setattr(life_recall, "search_journals_semantic", _fake_legacy)
    monkeypatch.setattr(cr, "recall_journal_multilingual", _fake_ml)
    same_url = "http://127.0.0.1:7997/jina-zh"
    s = settings.model_copy(update={"embed_url": same_url, "rag_embed_url": same_url, "cognition_retrieval_v2": "1"})
    sealer = Sealer(s.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        out = await life_recall.recall_journals(conn, sealer, "tea", settings=s, use_semantic=True)
    assert legacy_calls == 0
    assert out["ok"] is True and out["hit_count"] == 1
