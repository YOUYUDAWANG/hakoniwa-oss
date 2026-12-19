"""Wave 2 Pi 上下文工程不变量 · OCI 低风险子集回归测试（PI-4 + PI-6 后端纠正撤回链）。

严格解耦：零 deploy/wsl/* 依赖，涵盖纯单测与真实 PostgreSQL 16 集成回归。
"""

from __future__ import annotations

import hashlib
import json

import httpx
import pytest

from hakoniwa import chat_main, clock, context_builder as cb, nijika_bridge, portrait
from hakoniwa.brain import llm as hk_llm
from hakoniwa.seal import Sealer


@pytest.fixture
def sealer(settings) -> Sealer:
    return Sealer(settings.seal_key.get_secret_value())


def test_pi4_overflow_classifier_and_bounded_compaction_policy():
    """PI-4 分类器：先排除 429/限流，再精确识别 413/字节上限/显式溢出/静默溢出/零输出截断。"""
    # 1. 429 与 Bedrock "ThrottlingException: Too many tokens" 绝不能误判成上下文溢出
    assert hk_llm.classify_context_overflow("ThrottlingException: Too many tokens", status_code=429).is_overflow is False
    assert hk_llm.classify_context_overflow("ThrottlingException: Too many tokens", status_code=400).is_overflow is False
    assert hk_llm.classify_context_overflow("rate_limit_exceeded: too many tokens per minute", status_code=429).is_overflow is False
    assert hk_llm.classify_context_overflow("insufficient_quota: context_length_exceeded", status_code=403).is_overflow is False

    # 2. 精确词边界与非溢出错误防误判
    assert hk_llm.classify_context_overflow("bad arg my_request_too_large_flag", status_code=400).is_overflow is False
    assert hk_llm.classify_context_overflow("invalid_request_error: model_not_found", status_code=400).is_overflow is False

    # 3. 413 / 请求体字节超限 / 显式溢出
    assert hk_llm.classify_context_overflow("", status_code=413).kind == "payload_too_large"
    assert hk_llm.classify_context_overflow("decoded body exceeds 10485760 bytes", status_code=400).kind == "payload_too_large"
    assert hk_llm.classify_context_overflow("error code: request_too_large", status_code=400).kind == "payload_too_large"
    assert hk_llm.classify_context_overflow("prompt is too long: 210000 tokens > 200000", status_code=400).kind == "explicit"
    assert hk_llm.classify_context_overflow("max_tokens_exceeded: reduce the length of the messages", status_code=400).kind == "explicit"

    # 4. 静默溢出（stop 且 usage 超窗）与零输出截断（length 且 out=0 且接近满窗）
    assert hk_llm.classify_context_overflow(
        "", finish_reason="stop", tokens_in=180000, cache_read_tokens=20000, context_window=192000
    ).kind == "silent_stop"
    assert hk_llm.classify_context_overflow(
        "", finish_reason="length", tokens_in=191000, tokens_out=0, context_window=192000
    ).kind == "zero_output_length"
    # 正常 length（有输出或远未达窗口上限）不误判为溢出
    assert hk_llm.classify_context_overflow(
        "", finish_reason="length", tokens_in=80000, tokens_out=0, context_window=192000
    ).is_overflow is False
    assert hk_llm.classify_context_overflow(
        "", finish_reason="length", tokens_in=191500, tokens_out=256, context_window=192000
    ).is_overflow is False

    # 5. 有界单次 compact-and-retry 守门
    assert hk_llm.should_attempt_overflow_compaction(0) is True
    assert hk_llm.should_attempt_overflow_compaction(1) is False
    assert hk_llm.should_attempt_overflow_compaction(2) is False
    assert hk_llm.should_attempt_overflow_compaction(0, silent_overflow=True, allow_continue=False) is True
    assert hk_llm.should_attempt_overflow_compaction(0, silent_overflow=True, allow_continue=True) is False


@pytest.mark.asyncio
async def test_pi4_llm_overflow_skips_retries_and_preserves_429_retry(monkeypatch):
    """PI-4 实测 HTTP 通道：溢出永不走瞬断 3 次重试、不计网关故障；429 限流正常退避重试。"""
    monkeypatch.setattr(hk_llm, "backoff", lambda attempt: 0.0)
    cfg = hk_llm.Config(
        kind="openai",
        base_url="https://gw.test/v1",
        api_key="k",
        model_deep="m1",
        model_fast="m1",
        fallbacks="m2",
        enabled=True,
    )

    # 1. 502 包装上游溢出：严格 1 次请求、不切备选模型、不计网关故障
    calls_502 = 0

    def h_502(request: httpx.Request) -> httpx.Response:
        nonlocal calls_502
        calls_502 += 1
        return httpx.Response(502, text='{"error":{"message":"upstream: maximum context length exceeded"}}')

    client = hk_llm.LLM(cfg, transport=httpx.MockTransport(h_502))
    try:
        with pytest.raises(hk_llm.ContextOverflowError) as exc_info:
            await client.chat("m1", "sys", [{"role": "user", "content": "hi"}], [])
        assert calls_502 == 1
        assert exc_info.value.classification.kind == "explicit"
        assert hk_llm._is_gateway_fault(exc_info.value) is False
    finally:
        await client.aclose()

    # 2. HTTP 413 请求体过大：严格 1 次请求、分类 payload_too_large
    calls_413 = 0

    def h_413(request: httpx.Request) -> httpx.Response:
        nonlocal calls_413
        calls_413 += 1
        return httpx.Response(413, text="Request Entity Too Large")

    client = hk_llm.LLM(cfg, transport=httpx.MockTransport(h_413))
    try:
        with pytest.raises(hk_llm.ContextOverflowError) as exc_413:
            await client.chat("m1", "sys", [{"role": "user", "content": "hi"}], [])
        assert calls_413 == 1
        assert exc_413.value.classification.kind == "payload_too_large"
    finally:
        await client.aclose()

    # 3. 错误含 max_tokens_exceeded：绝不能被 _openai 的 max_tokens/max_completion_tokens 兜底循环二次重发
    calls_maxtok = 0

    def h_maxtok(request: httpx.Request) -> httpx.Response:
        nonlocal calls_maxtok
        calls_maxtok += 1
        return httpx.Response(400, text='{"error":{"code":"max_tokens_exceeded","message":"max_tokens_exceeded"}}')

    client = hk_llm.LLM(cfg, transport=httpx.MockTransport(h_maxtok))
    try:
        with pytest.raises(hk_llm.ContextOverflowError):
            await client.chat("m1", "sys", [{"role": "user", "content": "hi"}], [])
        assert calls_maxtok == 1
    finally:
        await client.aclose()

    # 4. SSE 流内 event.error 与非 SSE 200 JSON error 携带溢出：均精确抛出 ContextOverflowError
    def h_sse(request: httpx.Request) -> httpx.Response:
        body = 'data: {"error":{"message":"prompt is too long: 210000 tokens"}}\n\n'
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body.encode())

    client = hk_llm.LLM(cfg, transport=httpx.MockTransport(h_sse))
    try:
        with pytest.raises(hk_llm.ContextOverflowError):
            await client.chat("m1", "sys", [{"role": "user", "content": "hi"}], [])
    finally:
        await client.aclose()

    def h_json_err(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"error": {"message": "context_length_exceeded: reduce prompt"}})

    client = hk_llm.LLM(cfg, transport=httpx.MockTransport(h_json_err))
    try:
        with pytest.raises(hk_llm.ContextOverflowError):
            await client.chat("m1", "sys", [{"role": "user", "content": "hi"}], [])
    finally:
        await client.aclose()

    # 5. 200 OK 零输出 length 且达到 context_window：立刻抛 ContextOverflowError，不翻倍 max_tokens 重试
    calls_zlen = 0

    def h_zlen(request: httpx.Request) -> httpx.Response:
        nonlocal calls_zlen
        calls_zlen += 1
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": ""}, "finish_reason": "length"}],
                "usage": {"prompt_tokens": 191500, "completion_tokens": 0},
            },
        )

    client = hk_llm.LLM(cfg, transport=httpx.MockTransport(h_zlen))
    try:
        with pytest.raises(hk_llm.ContextOverflowError) as zexc:
            await client.chat("m1", "sys", [{"role": "user", "content": "hi"}], [], context_window=192000)
        assert calls_zlen == 1 and zexc.value.classification.kind == "zero_output_length"
    finally:
        await client.aclose()

    # 6. 429 Bedrock ThrottlingException("Too many tokens")：必须走退避重试（3 次后转备选模型），绝不误判为溢出
    calls_429 = 0

    def h_429(request: httpx.Request) -> httpx.Response:
        nonlocal calls_429
        calls_429 += 1
        if calls_429 <= 2:
            return httpx.Response(429, text='{"error":{"message":"ThrottlingException: Too many tokens"}}')
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "ok after throttle"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 10},
            },
        )

    client = hk_llm.LLM(cfg, transport=httpx.MockTransport(h_429))
    try:
        reply = await client.chat("m1", "sys", [{"role": "user", "content": "hi"}], [])
        assert calls_429 == 3 and reply.text == "ok after throttle"
    finally:
        await client.aclose()


@pytest.mark.asyncio(loop_scope="session")
async def test_pi6_pg_corrected_portrait_triggers_withdrawal_without_false_positives(pool, clean, settings, sealer):
    """PI-6 真实 PG16 端到端回归：用户纠正画像（status='corrected'）后，无关键词指代续聊也能触发
    withdrawn_portrait_refs + withdrawn_answer_digests，不泄露旧原文，不误伤纠正后共享前缀的新回复，
    也不把自然过期的 confirmed 画像误标成撤回。
    """
    from test_butler import FakeLLM, make_brain

    today = clock.today()
    brain, _ = await make_brain(pool, settings, FakeLLM(), today=today)
    old_claim = "露营炉具决定用轻量化钛合金柴火炉"
    new_claim = "露营炉具决定用轻量化酒精炉"
    old_reply = "上次定的是露营炉具决定用轻量化钛合金柴火炉。"
    new_reply = "明白，之后按露营炉具决定用轻量化酒精炉准备。"

    async with pool.acquire() as conn:
        tid = await chat_main.ensure_main_thread(conn, sealer)
        await cb.set_mode(conn, "inject")
        old_id = await conn.fetchval(
            """INSERT INTO portrait_items(facet, text, quotes, status, seen_at, created_on)
               VALUES ('want', $1, $2, 'confirmed', $3, $3) RETURNING id""",
            sealer.seal(old_claim), sealer.seal("[]"), today,
        )
        # 先种一条当日有效的 focus 并真实交付一次，之后再把 seen_at 调旧至 20 天前模拟自然过期（status 仍为 confirmed），
        # 验证「曾交付但仅自然过期」绝不会被误塞进 withdrawn_portrait_refs。
        expired_id = await conn.fetchval(
            """INSERT INTO portrait_items(facet, text, quotes, status, seen_at, created_on)
               VALUES ('focus', $1, $2, 'confirmed', $3, $3) RETURNING id""",
            sealer.seal("早稻田上月组会临时议程安排"), sealer.seal("[]"), today,
        )

    route = {"chat_thread_id": tid, "main_thread": True, "_caller_scopes": ["sealed"]}

    # Turn 0：先让 focus 条目真实交付一次并完成，再将其老化 20 天
    _, _, q0 = await brain._begin_full("ask", "owner", "早稻田上月组会临时议程怎么排？", None, "fast", route)
    assert q0
    t0 = await nijika_bridge.claim_task(pool, sealer, host="test", lane="chat")
    assert t0 and t0["context"]["portrait_refs"] == [f"portrait:{expired_id}"]
    await nijika_bridge.complete_task(pool, sealer, brain, {"task_id": q0, "status": "done", "reply": "收到议程"})
    async with pool.acquire() as conn:
        await conn.execute("UPDATE portrait_items SET seen_at=$2::date - 20 WHERE id=$1", expired_id, today)

    # Turn 1：命中有关键词的问题，认领并落库 portrait_refs=['portrait:<old_id>']
    _, _, q1 = await brain._begin_full("ask", "owner", "露营炉具上次怎么定的？", None, "fast", route)
    assert q1
    t1 = await nijika_bridge.claim_task(pool, sealer, host="test", lane="chat")
    assert t1 and t1["task_id"] == q1
    assert t1["context"]["portrait_refs"] == [f"portrait:{old_id}"]
    await nijika_bridge.complete_task(pool, sealer, brain, {"task_id": q1, "status": "done", "reply": old_reply})

    async with pool.acquire() as conn:
        u1 = await conn.fetchval(
            "INSERT INTO chat_messages(thread_id, role, speaker, parts, status) VALUES ($1, 'user', 'user', $2, 'done') RETURNING id",
            tid, sealer.seal(json.dumps([{"type": "text", "text": "露营炉具上次怎么定的？"}], ensure_ascii=False)),
        )
        a1 = await conn.fetchval(
            "INSERT INTO chat_messages(thread_id, parent_id, role, speaker, parts, status) VALUES ($1, $2, 'assistant', 'nijika', $3, 'done') RETURNING id",
            tid, u1, sealer.seal(json.dumps([{"type": "text", "text": old_reply}], ensure_ascii=False)),
        )
        # 用户调用真实纠正事务 portrait.decide(..., "correct", ...) → old_id 变为 status='corrected'
        decided = await portrait.decide(conn, sealer, old_id, "correct", new_claim, today, "owner:chat")
        assert decided["status"] == "corrected" and decided["replaced_by"] != old_id

        # 纠正后新一轮回复（与旧说法共享 10 字前缀「露营炉具决定用轻量化」），不得被误判作废
        u2 = await conn.fetchval(
            "INSERT INTO chat_messages(thread_id, parent_id, role, speaker, parts, status) VALUES ($1, $2, 'user', 'user', $3, 'done') RETURNING id",
            tid, a1, sealer.seal(json.dumps([{"type": "text", "text": "记住改酒精炉"}], ensure_ascii=False)),
        )
        await conn.execute(
            "INSERT INTO chat_messages(thread_id, parent_id, role, speaker, parts, status) VALUES ($1, $2, 'assistant', 'nijika', $3, 'done')",
            tid, u2, sealer.seal(json.dumps([{"type": "text", "text": new_reply}], ensure_ascii=False)),
        )

    # Turn 3：用户用无关键词指代提问，后端必须照样下发 withdrawn_portrait_refs + withdrawn_answer_digests
    _, _, q3 = await brain._begin_full("ask", "owner", "那件事照上次说好的办吗？", None, "fast", route)
    assert q3
    t3 = await nijika_bridge.claim_task(pool, sealer, host="test", lane="chat")
    assert t3 and t3["task_id"] == q3
    assert t3["context"]["withdrawn_portrait_refs"] == [f"portrait:{old_id}"]
    assert f"portrait:{expired_id}" not in t3["context"]["withdrawn_portrait_refs"]
    assert t3["context"]["withdrawn_answer_digests"] == [hashlib.sha256(old_reply.encode()).hexdigest()]
    assert hashlib.sha256(new_reply.encode()).hexdigest() not in t3["context"]["withdrawn_answer_digests"]
    assert old_claim not in str(t3["context"]["withdrawn_answer_digests"])


@pytest.mark.asyncio
async def test_pi4_chat_cached_tokens_not_double_counted_and_silent_stop_tracks_emitted():
    """CL-F1 & CL-F2 回归：97% 缓存命中在 60% 窗口绝不因重复相加 cache_read_tokens 误判 silent_stop；
    流式已吐正文后命中 silent_stop 必须保留 emitted_visible_output=True。
    """
    # 1. OpenAI 97% 缓存命中（total prompt_tokens=120000, cached_tokens=116400, 占 200k 窗口 60%）：正常放行
    cfg_oa = hk_llm.Config(
        kind="openai", base_url="https://gw.test/v1", api_key="k",
        model_deep="m1", model_fast="m1", enabled=True,
    )

    def h_oa_cached(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "一切正常"}, "finish_reason": "stop"}],
                "usage": {
                    "prompt_tokens": 120000,
                    "completion_tokens": 42,
                    "prompt_tokens_details": {"cached_tokens": 116400},
                },
            },
        )

    client = hk_llm.LLM(cfg_oa, transport=httpx.MockTransport(h_oa_cached))
    try:
        reply = await client.chat("m1", "sys", [{"role": "user", "content": "hi"}], [], context_window=200000)
        assert reply.text == "一切正常"
        assert reply.tokens_in == 120000 and reply.cache_read_tokens == 116400
    finally:
        await client.aclose()

    # 2. Anthropic split_cache（input_tokens=3600 + cache_read=116400 -> 归一化 tokens_in=120000, 60% 窗口）：正常放行
    cfg_an = hk_llm.Config(
        kind="anthropic", base_url="https://gw.test/v1", api_key="k",
        model_deep="m1", model_fast="m1", enabled=True,
    )

    def h_an_cached(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "content": [{"type": "text", "text": "Anthropic正常"}],
                "stop_reason": "stop",
                "usage": {"input_tokens": 3600, "cache_read_input_tokens": 116400, "output_tokens": 20},
            },
        )

    client = hk_llm.LLM(cfg_an, transport=httpx.MockTransport(h_an_cached))
    try:
        reply = await client.chat("m1", "sys", [{"role": "user", "content": "hi"}], [], context_window=200000)
        assert reply.text == "Anthropic正常"
        assert reply.tokens_in == 120000 and reply.cache_read_tokens == 116400
    finally:
        await client.aclose()

    # 3. CL-F2：真实 silent_stop（prompt_tokens=205000 > 200000）在流式已吐正文时保留 emitted_visible_output=True
    streamed: list[str] = []

    async def on_text(chunk: str) -> None:
        if chunk:
            streamed.append(chunk)

    def h_silent_sse(request: httpx.Request) -> httpx.Response:
        body = (
            'data: {"choices":[{"index":0,"delta":{"content":"先说结论"},"finish_reason":null}]}\n\n'
            'data: {"choices":[{"index":0,"delta":{},"finish_reason":"stop"}],"usage":{"prompt_tokens":205000,"completion_tokens":10}}\n\n'
            'data: [DONE]\n\n'
        )
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body.encode())

    client = hk_llm.LLM(cfg_oa, transport=httpx.MockTransport(h_silent_sse))
    try:
        with pytest.raises(hk_llm.ContextOverflowError) as exc_stream:
            await client.chat("m1", "sys", [{"role": "user", "content": "hi"}], [], on_text=on_text, context_window=200000)
        assert exc_stream.value.classification.kind == "silent_stop"
        assert exc_stream.value.emitted_visible_output is True
        assert streamed and streamed[-1] == "先说结论"

        # 非流式（on_text=None）未对外输出，emitted_visible_output 保持 False
        with pytest.raises(hk_llm.ContextOverflowError) as exc_nonstream:
            await client.chat("m1", "sys", [{"role": "user", "content": "hi"}], [], context_window=200000)
        assert exc_nonstream.value.classification.kind == "silent_stop"
        assert exc_nonstream.value.emitted_visible_output is False
    finally:
        await client.aclose()


@pytest.mark.asyncio(loop_scope="session")
async def test_pi6_pg_chained_correction_and_cross_row_overlap_do_not_invalidate_live_answers(pool, clean, sealer):
    """CL-F3 真实 PG16 回归：链式纠正（A→B→改回 A）与跨行共享 9-gram 短语时，全局扣减现行 confirmed 行片段，
    绝不误杀当前仍有效的回答，同时精确作废已失效的旧回答。
    """
    today = clock.today()
    claim_a = "水彩起稿固定先铺普鲁士蓝冷底"
    claim_b = "水彩起稿改成先铺赭石暖底方案"
    claim_d = "周四早稻田组会汇报提前一小时准备"
    claim_e = "周四早稻田组会汇报提前一小时演练"

    reply_a = f"按之前定好的{claim_a}来画。"
    reply_b = f"那我们按{claim_b}来画。"
    reply_d = f"记住{claim_d}。"
    reply_e = f"提醒你{claim_e}。"

    async with pool.acquire() as conn:
        tid = await chat_main.ensure_main_thread(conn, sealer)
        id_a = await conn.fetchval(
            "INSERT INTO portrait_items(facet, text, quotes, status, seen_at, created_on) VALUES ('want', $1, $2, 'confirmed', $3, $3) RETURNING id",
            sealer.seal(claim_a), sealer.seal("[]"), today,
        )
        # 链式纠正：A → B → 改回 A（此时 A 与 B 都是 status='corrected'，新 C=A 是 status='confirmed'）
        step1 = await portrait.decide(conn, sealer, id_a, "correct", claim_b, today, "owner:chat")
        step2 = await portrait.decide(conn, sealer, step1["replaced_by"], "correct", claim_a, today, "owner:chat")
        assert step2["status"] == "corrected" and step2["replaced_by"]

        # 跨行共享 14 字前缀：D 被 drop，E 现行 confirmed
        id_d = await conn.fetchval(
            "INSERT INTO portrait_items(facet, text, quotes, status, seen_at, created_on) VALUES ('want', $1, $2, 'confirmed', $3, $3) RETURNING id",
            sealer.seal(claim_d), sealer.seal("[]"), today,
        )
        await portrait.decide(conn, sealer, id_d, "drop", "", today, "owner:chat")
        await conn.execute(
            "INSERT INTO portrait_items(facet, text, quotes, status, seen_at, created_on) VALUES ('want', $1, $2, 'confirmed', $3, $3)",
            sealer.seal(claim_e), sealer.seal("[]"), today,
        )

        # 按父子链依次插入 4 条助手回复，确保全在最近 48 条可见分支内
        parent_id = None
        for ans in (reply_b, reply_d, reply_a, reply_e):
            parent_id = await conn.fetchval(
                "INSERT INTO chat_messages(thread_id, parent_id, role, speaker, parts, status) VALUES ($1, $2, 'assistant', 'nijika', $3, 'done') RETURNING id",
                tid, parent_id, sealer.seal(json.dumps([{"type": "text", "text": ans}], ensure_ascii=False)),
            )

        digests = set(await cb.withdrawn_answer_digests(conn, sealer, tid))
        assert hashlib.sha256(reply_b.encode()).hexdigest() in digests
        assert hashlib.sha256(reply_d.encode()).hexdigest() in digests
        assert hashlib.sha256(reply_a.encode()).hexdigest() not in digests
        assert hashlib.sha256(reply_e.encode()).hexdigest() not in digests
