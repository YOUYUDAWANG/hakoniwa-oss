"""P0 转化回归与不变量测试：
1) M1 重复向量计算消除（同模型同 content_hash 跨表零 HTTP 复用、画像共享视图零泄漏复用、进程内跨模块共享缓存与批内去重）；
2) R1a 短录音单次合并清洗（短且低歧义 1 次调用保真承诺/金额/截止日期/说话人/不确定性、复杂长场次保二段深度、缺对话复用规划防重跑、截断平滑回退）。
"""

from __future__ import annotations

import asyncio
from datetime import date
import json
import re
from typing import Any

import httpx
import pytest

from hakoniwa import cognition_retrieval as cr, domains, knowledge_prism, native_memory, portrait, transcript_clean as tc
from hakoniwa.brain import llm as brain_llm
from hakoniwa.config import Settings
from hakoniwa.seal import Sealer

_ASYNC = pytest.mark.asyncio(loop_scope="session")


def _det_vec(text: str, dim: int = native_memory.EMBED_DIM) -> list[float]:
    seed = sum(ord(ch) for ch in text) % 97 + 1
    return [round(((seed + (i % 13)) % 19) / 20.0, 4) for i in range(dim)]


@_ASYNC
async def test_m1_shared_vector_compute_dedups_cross_table_and_in_process(pool, clean, settings):
    """同模型同内容哈希下：journal_embeddings 与 journal_rag_embeddings 跨表零 HTTP 复用；
    改字后绝不误复用旧向量；portrait 全量与 ::shared 仅在授权文本一致时复用、带 quotes/prior_text 绝不泄漏。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    http_calls: list[tuple[str, list[str]]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        inputs = list(body.get("inputs") or body.get("input") or [])
        http_calls.append((str(req.url), inputs))
        if "/v1/" in str(req.url) or str(req.url).endswith("/embeddings"):
            return httpx.Response(200, json={
                "data": [{"index": i, "embedding": _det_vec(t, 8)} for i, t in enumerate(inputs)],
                "usage": {"total_tokens": len(inputs) * 8},
            })
        return httpx.Response(200, json=[_det_vec(t) for t in inputs])

    tr = httpx.MockTransport(handler)
    embed_url = "http://mock-tei.local:7997/jina-zh"
    cfg = Settings(embed_url=embed_url, rag_embed_url=embed_url, rag_embed_model=native_memory.EMBED_MODEL)

    async with pool.acquire() as conn:
        j1 = await domains.create(conn, domains.get_collection("journal"), {"on_date": "2026-11-10", "body": "上午在涩谷和供应商核对了包装报价"}, sealer, "owner", "web")
        j2 = await domains.create(conn, domains.get_collection("journal"), {"on_date": "2026-11-11", "body": "晚上复盘了下周发版清单"}, sealer, "owner", "web")

    # 1) 先同步 native journal_embeddings（发 1 次批量 HTTP）
    r_nat = await native_memory.sync_embeddings(pool, sealer, cfg, transport=tr)
    assert r_nat["ok"] and r_nat["embedded"] == 2 and r_nat["reused"] == 0
    assert len(http_calls) == 1

    # 2) 再同步 journal_rag_embeddings（同模型同哈希 -> 100% 跨表复用，0 次 HTTP）
    async with pool.acquire() as conn:
        r_rag = await cr.sync_journal_rag_embeddings(
            conn, sealer, embed_url=embed_url, model=native_memory.EMBED_MODEL, transport=tr,
        )
        assert r_rag["ok"] and r_rag["embedded"] == 0 and r_rag["reused"] == 2
        assert len(http_calls) == 1
        # 反向场景：清空 journal_embeddings 后再跑 native sync，也应从 journal_rag_embeddings 零 HTTP 复用
        await conn.execute("DELETE FROM journal_embeddings")
    r_nat2 = await native_memory.sync_embeddings(pool, sealer, cfg, transport=tr)
    assert r_nat2["ok"] and r_nat2["embedded"] == 0 and r_nat2["reused"] == 2
    assert len(http_calls) == 1

    # 3) 修改 j1 正文后触发 content_hash 变化：绝不复用过期向量，必须重新嵌入 j1
    async with pool.acquire() as conn:
        await domains.update(conn, domains.get_collection("journal"), j1["id"], {"body": "上午在新宿重谈了物流报价"}, sealer, actor="owner")
        r_rag2 = await cr.sync_journal_rag_embeddings(
            conn, sealer, embed_url=embed_url, model=native_memory.EMBED_MODEL, transport=tr,
        )
        assert r_rag2["embedded"] == 1 and r_rag2["reused"] == 0
        assert len(http_calls) == 2

    # 4) 进程内共享计算缓存：native_memory、cognition_retrieval 与 knowledge_prism 查同一 TEI 文本只发 1 次 HTTP
    before = len(http_calls)
    v1 = (await native_memory.embed_texts(["包装报价与物流", "包装报价与物流"], embed_url, transport=tr))[0]
    v2 = (await cr.embed_texts_rag(["包装报价与物流"], embed_url, model=native_memory.EMBED_MODEL, is_query=True, transport=tr))[0][0]
    v3 = (await knowledge_prism._embed_texts(embed_url, ["包装报价与物流"], transport=tr) or [[]])[0]
    assert len(http_calls) == before + 1
    assert v1 == v2 == v3

    # OpenAI Qwen3 端点下 is_query=True 与 is_query=False 绝不串缓存；TEI 同地址下不同 model 也不串缓存且拒收错误维度
    oai_url = "http://mock-qwen.local/v1/embeddings"
    before_oai = len(http_calls)
    await cr.embed_texts_rag(["same text"], oai_url, model="Qwen/Qwen3-Embedding-0.6B", is_query=False, transport=tr)
    await cr.embed_texts_rag(["same text"], oai_url, model="Qwen/Qwen3-Embedding-0.6B", is_query=True, transport=tr)
    assert len(http_calls) == before_oai + 2

    # 回归 Grok Blocking #3：TEI 地址下不同模型/不同维度绝不串缓存，且错误维度绝不污染 native/prism
    def bad_dim_handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        inputs = list(body.get("inputs") or [])
        return httpx.Response(200, json=[[1.0, 0.2, 0.3, 0.4] for _ in inputs])

    bad_tr = httpx.MockTransport(bad_dim_handler)
    await cr.embed_texts_rag(["维度隔离测试"], embed_url, model="custom-4d-model", is_query=True, transport=bad_tr)
    assert await knowledge_prism._embed_texts(embed_url, ["维度隔离测试"], transport=bad_tr) is None
    with pytest.raises(native_memory.NativeMemoryError):
        await native_memory.embed_texts(["维度隔离测试"], embed_url, transport=bad_tr)

    # 回归 Grok Blocking #4：跨表/对侧复用若维度与当前模型表已有维度或实时端点不一致，绝不混写不同维度
    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO journal_rag_embeddings(journal_id, model, content_hash, embedding)
               VALUES ($1, $2, 'dummy', '[0.1,0.2,0.3,0.4]'::vector)
               ON CONFLICT (journal_id, model) DO UPDATE SET embedding = EXCLUDED.embedding, content_hash = EXCLUDED.content_hash""",
            j2["id"], "dim-guard-model",
        )
        # 用 mock 8d 端点同步 j1/j2 到同 model，目标表已有 4d 行，验证不会把 768d 的 journal_embeddings 混抄进去
        await conn.execute("UPDATE journal_embeddings SET model = 'dim-guard-model' WHERE journal_id = $1", j1["id"])
        r_dim = await cr.sync_journal_rag_embeddings(
            conn, sealer, embed_url=oai_url, model="dim-guard-model", transport=tr,
        )
        assert r_dim["reused"] == 0 and r_dim["embedded"] >= 1
        await conn.execute("DELETE FROM journal_rag_embeddings WHERE model = 'dim-guard-model'")
        await conn.execute("UPDATE journal_embeddings SET model = $1 WHERE journal_id = $2", native_memory.EMBED_MODEL, j1["id"])

    # 5) 画像全量与 ::shared 复用边界：无 quotes/prior_text 的共享条目零 HTTP 复用；带私密 quotes 的条目哈希不同必独立嵌入
    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO portrait_items(facet, text, status, share, quotes, seen_at, created_on)
               VALUES ('drive', $1, 'confirmed', true, '', CURRENT_DATE, CURRENT_DATE),
                      ('drive', $2, 'confirmed', true, $3, CURRENT_DATE, CURRENT_DATE)""",
            sealer.seal("喝咖啡只喝手冲浅烘"),
            sealer.seal("周末喜欢独处画画"),
            sealer.seal(json.dumps([{"quote": "私密原话不进共享视图"}], ensure_ascii=False)),
        )
        before_p = len(http_calls)
        p_full = await cr.sync_portrait_embeddings(conn, sealer, embed_url=oai_url, model="Qwen/Qwen3-Embedding-0.6B", shared_only=False, transport=tr)
        assert p_full["embedded"] == 2 and p_full["reused"] == 0 and len(http_calls) == before_p + 1
        p_sh = await cr.sync_portrait_embeddings(conn, sealer, embed_url=oai_url, model="Qwen/Qwen3-Embedding-0.6B", shared_only=True, transport=tr)
        assert p_sh["reused"] == 1 and p_sh["embedded"] == 1 and len(http_calls) == before_p + 2
        assert "私密原话" not in " ".join(http_calls[-1][1])


def test_r1a_short_recording_single_pass_preserves_contracts_and_gates_complex_sessions():
    """R1a 短且低歧义录音 1 次调用完成规划+精洗并保真承诺/金额/截止日期/说话人/不确定性；
    高混说/长场次走完整二段；单次漏对话时复用规划仅补 Step 2；截断平滑回退。"""
    cfg = brain_llm.Config(
        kind="openai", base_url="https://mock.local", api_key="k",
        model_deep="m-deep", model_fast="m-fast", enabled=True,
    )
    short_turns = [
        {"idx": 0, "time_label": "14:00", "speaker_label": "陈老师", "is_self": False, "text": "下周三前我把两百万日元的报价单发你"},
        {"idx": 1, "time_label": "14:01", "speaker_label": "我", "is_self": True, "text": "好，我周四回复并确认梅炉对接时间"},
        {"idx": 2, "time_label": "14:02", "speaker_label": "旁人", "is_self": False, "text": "服务员加两杯冰水"},
    ]
    assert tc.is_short_clean_eligible(short_turns) == (True, "short_unambiguous")

    # 准入门禁验证（含 Grok Blocking #2 回归）：<4 行混说、raw_speaker 含混、匿名说话人占主体、超 4 人、超长、已有断点一律走二段深度
    mixed_turns = [{"idx": i, "speaker_label": "多人混着说", "is_self": False, "text": "甲问乙答混在一起"} for i in range(6)]
    assert tc.is_short_clean_eligible(mixed_turns) == (False, "high_mixed_speaker_ratio")
    short_mixed = [{"idx": i, "speaker_label": "陈老师", "raw_speaker": "多人混着说", "is_self": False, "text": "混着说"} for i in range(3)]
    assert tc.is_short_clean_eligible(short_mixed) == (False, "high_mixed_speaker_ratio")
    unsep_turns = [{"idx": i, "speaker_label": "说话人", "raw_speaker": f"说话人 {i % 2 + 1}", "is_self": False, "text": "未分离问答内容"} for i in range(4)]
    assert tc.is_short_clean_eligible(unsep_turns) == (False, "unseparated_speakers")
    many_spks = [{"idx": i, "speaker_label": f"人{i}", "is_self": False, "text": "发言"} for i in range(6)]
    assert tc.is_short_clean_eligible(many_spks) == (False, "too_many_speakers")
    long_turns = [{"idx": i, "speaker_label": "我", "is_self": True, "text": "讨论细节" * 20} for i in range(50)]
    assert tc.is_short_clean_eligible(long_turns) == (False, "too_long")
    assert tc.is_short_clean_eligible(short_turns, existing_plan={"sections": [{"from": 0, "to": 2}]}) == (False, "existing_plan")

    # 1) 正常短录音：1 次调用完成，输出契约完整保真
    calls_1: list[int] = []

    def ok_handler(req: httpx.Request) -> httpx.Response:
        calls_1.append(1)
        body = {
            "title": "与陈老师核对报价单",
            "summary": "陈老师答应下周三前发两百万日元报价单，我周四回复并确认煤炉对接。",
            "participants": [{"label": "我", "is_self": True, "clues": ""}, {"label": "陈老师", "is_self": False, "clues": "报价方"}],
            "fixes": [{"heard": "梅炉", "should": "煤炉", "certain": True}],
            "sections": [
                {"from": 0, "to": 1, "kind": "topic", "keep": True, "title": "报价与时间安排"},
                {"from": 2, "to": 2, "kind": "chitchat", "keep": False, "title": "点水插曲"},
            ],
            "dialogue_sections": [{
                "title": "报价与时间安排", "from": 0, "to": 1,
                "entries": [
                    {"speaker": "陈老师", "is_self": False, "inferred": False, "time": "14:00", "idxs": [0], "text": "下周三前我把两百万日元的报价单发你。"},
                    {"speaker": "我", "is_self": True, "inferred": False, "time": "14:01", "idxs": [1], "text": "好，我周四回复并确认煤炉〔原听写：梅炉〕对接时间。"},
                ],
            }],
        }
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": json.dumps(body, ensure_ascii=False)}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 10, "completion_tokens": 10}})

    clean_1, err_1 = asyncio.run(tc.clean_session_v3(turns=short_turns, on_d="2026-12-06", cfg=cfg, llm_transport=httpx.MockTransport(ok_handler)))
    assert err_1 == "" and clean_1 is not None and len(calls_1) == 1
    assert tc.dialogue_ready(clean_1) and tc.tidy_complete(clean_1)
    assert clean_1["tidy"]["mode"] == "short_single_pass"
    entries = clean_1["dialogue"]["sections"][0]["entries"]
    assert "两百万日元" in entries[0]["text"] and "下周三前" in entries[0]["text"] and entries[0]["speaker"] == "陈老师"
    assert "周四" in entries[1]["text"] and "〔原听写：梅炉〕" in entries[1]["text"] and entries[1]["is_self"] is True
    assert clean_1["dropped_count"] == 1 and clean_1["kept_count"] == 2
    self_idxs, other_idxs = tc.dialogue_self_turn_indices(clean_1)
    assert self_idxs == {1} and other_idxs == {0}

    # 2) 单次输出漏掉 dialogue_sections：复用已产出 plan（触发 on_plan）仅补跑 Step 2，总计 2 次而非 3 次
    calls_2: list[int] = []
    saved_plans: list[dict] = []

    def partial_handler(req: httpx.Request) -> httpx.Response:
        calls_2.append(1)
        joined = "\n".join(str(m.get("content") or "") for m in json.loads(req.content)["messages"])
        if "【整场原始听写稿】" in joined:
            body = {
                "title": "与陈老师核对报价单", "summary": "确认两百万日元报价单和周四回复。",
                "participants": [{"label": "我", "is_self": True, "clues": ""}], "fixes": [],
                "sections": [{"from": 0, "to": 1, "kind": "topic", "keep": True, "title": "报价"}],
            }
        else:
            body = {"sections": [{"title": "报价", "from": 0, "to": 1, "entries": [
                {"speaker": "陈老师", "is_self": False, "inferred": False, "time": "14:00", "idxs": [0], "text": "下周三前发报价单。"},
                {"speaker": "我", "is_self": True, "inferred": False, "time": "14:01", "idxs": [1], "text": "周四回复。"},
            ]}]}
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": json.dumps(body, ensure_ascii=False)}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 10, "completion_tokens": 10}})

    async def _on_plan(p: dict) -> None:
        saved_plans.append(p)

    clean_2, err_2 = asyncio.run(tc.clean_session_v3(turns=short_turns, on_d="2026-12-06", cfg=cfg, on_plan=_on_plan, llm_transport=httpx.MockTransport(partial_handler)))
    assert err_2 == "" and clean_2 is not None and len(calls_2) == 2 and len(saved_plans) == 1
    assert clean_2["tidy"]["mode"] == "staged_v3"

    # 3) 回归 Grok Blocking #1：单次输出漏句、过度浓缩丢金额、或说话人全塌缩成「我」时，绝不放行，必复用规划回退 Step 2
    four_turns = [
        {"idx": 0, "time_label": "14:00", "speaker_label": "陈老师", "is_self": False, "text": "下周三前我把两百万日元的报价单发你"},
        {"idx": 1, "time_label": "14:01", "speaker_label": "我", "is_self": True, "text": "周四前一定回复"},
        {"idx": 2, "time_label": "14:02", "speaker_label": "陈老师", "is_self": False, "text": "尾款三万，截止日期是12月20日，这个我还不确定"},
        {"idx": 3, "time_label": "14:03", "speaker_label": "我", "is_self": True, "text": "好，我让煤炉对接的人核对一下"},
    ]
    for bad_entries in (
        # 反例 A：4 行只盖 1 行且丢数字
        [{"speaker": "我", "is_self": True, "inferred": False, "time": "14:00", "idxs": [0], "text": "报价的事我来处理。"}],
        # 反例 B：行号全盖但极度浓缩成一句话、丢光数字
        [{"speaker": "陈老师", "is_self": False, "inferred": False, "time": "14:00", "idxs": [0, 1, 2, 3], "text": "后面几句我都答应了。"}],
        # 反例 C：全塌缩成「我」（陈老师的两句被归成本人）
        [
            {"speaker": "我", "is_self": True, "inferred": False, "time": "14:00", "idxs": [0, 1], "text": "下周三前发两百万日元报价单，周四前回复。"},
            {"speaker": "我", "is_self": True, "inferred": False, "time": "14:02", "idxs": [2, 3], "text": "尾款三万12月20日截止，还不确定，找煤炉核对。"},
        ],
    ):
        c_bad: list[int] = []

        def bad_merged_handler(req: httpx.Request, _entries=bad_entries, _cnt=c_bad) -> httpx.Response:
            _cnt.append(1)
            joined = "\n".join(str(m.get("content") or "") for m in json.loads(req.content)["messages"])
            if "【整场原始听写稿】" in joined:
                body = {
                    "title": "与陈老师核对报价", "summary": "谈两百万报价与三万尾款截止日。",
                    "participants": [{"label": "我", "is_self": True, "clues": ""}, {"label": "陈老师", "is_self": False, "clues": ""}],
                    "fixes": [],
                    "sections": [{"from": 0, "to": 3, "kind": "topic", "keep": True, "title": "报价与尾款"}],
                    "dialogue_sections": [{"title": "报价与尾款", "from": 0, "to": 3, "entries": _entries}],
                }
            else:
                body = {"sections": [{"title": "报价与尾款", "from": 0, "to": 3, "entries": [
                    {"speaker": "陈老师", "is_self": False, "inferred": False, "time": "14:00", "idxs": [0], "text": "下周三前把两百万日元报价单发你。"},
                    {"speaker": "我", "is_self": True, "inferred": False, "time": "14:01", "idxs": [1], "text": "周四前一定回复。"},
                    {"speaker": "陈老师", "is_self": False, "inferred": False, "time": "14:02", "idxs": [2], "text": "尾款三万，截止12月20日，我还不确定。"},
                    {"speaker": "我", "is_self": True, "inferred": False, "time": "14:03", "idxs": [3], "text": "好，让煤炉对接核对。"},
                ]}]}
            return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": json.dumps(body, ensure_ascii=False)}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 10, "completion_tokens": 10}})

        cl_fb, er_fb = asyncio.run(tc.clean_session_v3(turns=four_turns, on_d="2026-12-06", cfg=cfg, llm_transport=httpx.MockTransport(bad_merged_handler)))
        assert er_fb == "" and cl_fb is not None and len(c_bad) == 2 and cl_fb["tidy"]["mode"] == "staged_v3"

    # 4) 429 限流立即止损，不回退到二段规划（LLM 客户端内部自带 3 次退避，总计 <=3 次而非 6 次）
    calls_429: list[int] = []

    def rl_handler(_req: httpx.Request) -> httpx.Response:
        calls_429.append(1)
        return httpx.Response(429, json={"error": "rate limit"})

    clean_3, err_3 = asyncio.run(tc.clean_session_v3(turns=short_turns, on_d="2026-12-06", cfg=cfg, llm_transport=httpx.MockTransport(rl_handler)))
    assert clean_3 is None and err_3 == tc.RATE_LIMITED_NOTE and len(calls_429) == 3
