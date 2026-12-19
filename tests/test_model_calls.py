"""调模型一处记账、一处查上限（docs/backend-standard.md 规范 8，2026-11-15 阶段 4）。

以前设置页的「用量」只加总 butler_runs 和附件识别：收信抽取（每 2 分钟）、复盘清洗、起标题都调模型但不记；
每日上限只在旧大脑那条路上、而且只在桥不在线时查。现在 brain/llm.py 的 LLM.chat 每次记一行（model_calls），
后台的到了上限不再调，用户亲自发起的照常。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import httpx
import pytest

from hakoniwa import mail, ops_health
from hakoniwa.brain import llm
from hakoniwa.brain.llm import LLM, Config, OverBudget
from hakoniwa.seal import Sealer

CFG = Config("openai", "https://gw.test/v1", "sk", "m", "", True)


def _gateway(text: str = "好", tin: int = 100, tout: int = 20) -> httpx.MockTransport:
    calls = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(req)
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": text}, "finish_reason": "stop"}],
                                         "usage": {"prompt_tokens": tin, "completion_tokens": tout}})
    t = httpx.MockTransport(handler)
    t.calls = calls   # type: ignore[attr-defined]
    return t


@pytest.fixture
def bound(pool):
    ops_health.bind_pool(pool)
    yield pool
    ops_health.bind_pool(None)


async def _cap(conn, n: int | None) -> None:
    if n is None:
        await conn.execute("DELETE FROM settings WHERE key=$1", llm.BUDGET_KEY)
    else:
        await conn.execute("""INSERT INTO settings(key, value, updated_by) VALUES ($1, $2, 'test')
                              ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value""", llm.BUDGET_KEY, str(n))


@pytest.mark.asyncio(loop_scope="session")
async def test_every_call_is_recorded_with_its_purpose(bound, clean):
    assert ops_health.get_pool() is bound and llm._pool() is bound
    t = _gateway()
    client = LLM(CFG, transport=t, purpose="chat.title")
    await client.chat("m", "sys", [{"role": "user", "content": "hi"}], [])
    await client.chat("m", "sys", [{"role": "user", "content": "hi"}], [], purpose="nexts.draft")   # 调用处也能改
    await LLM(CFG, transport=t).chat("m", "sys", [{"role": "user", "content": "hi"}], [])          # 没标来源的
    async with bound.acquire() as c:
        rows = [(r["purpose"], r["interactive"], r["tokens_in"], r["tokens_out"], r["ok"])
                for r in await c.fetch("SELECT * FROM model_calls ORDER BY id")]
        u = await llm.usage(c)
    assert rows == [("chat.title", False, 100, 20, True), ("nexts.draft", True, 100, 20, True), ("unknown", False, 100, 20, True)]
    assert u["today"]["tokens"] == 360 and u["today"]["runs"] == 3
    assert u["today"]["interactive_tokens"] == 120 and u["today"]["background_tokens"] == 240
    assert u["today"]["by_purpose"]["chat.title"] == {"tokens": 120, "runs": 1}
    assert u["week"]["by_job"]["起标题"] == {"tokens": 120, "runs": 1}   # 旧设置页拿键直接显示，给人看的叫法
    assert "虹夏" in u["scope_note"] and "缓存命中" in u["scope_note"]


@pytest.mark.asyncio(loop_scope="session")
async def test_budget_is_observability_only_and_never_blocks_calls(bound, clean):
    """W1-6 / ref：已彻底移除每日 token 上限，model_calls 仅做观测记账，不拒调模型。"""
    async with bound.acquire() as c:
        await c.execute("INSERT INTO model_calls(purpose, interactive, tokens_in, tokens_out) VALUES ('mail.extract', false, 7000, 1000)")
    t = _gateway()
    bg_reply = await LLM(CFG, transport=t, purpose="mail.extract").chat("m", "sys", [{"role": "user", "content": "x"}], [])
    user_reply = await LLM(CFG, transport=t, purpose="nexts.draft").chat("m", "sys", [{"role": "user", "content": "x"}], [])
    assert bg_reply.text == "好" and user_reply.text == "好" and len(t.calls) == 2
    async with bound.acquire() as c:
        refused = await c.fetchrow("SELECT purpose, ok, error FROM model_calls WHERE NOT ok")
        u = await llm.usage(c)
    assert refused is None
    assert u["today"]["runs"] == 3 and "daily_tokens" not in u


@pytest.mark.asyncio(loop_scope="session")
async def test_failed_call_is_recorded(bound, clean):
    def handler(req):
        return httpx.Response(400, text="bad request")
    with pytest.raises(llm.LLMError):
        await LLM(CFG, transport=httpx.MockTransport(handler), purpose="review.clean").chat("m", "s", [{"role": "user", "content": "x"}], [])
    async with bound.acquire() as c:
        row = await c.fetchrow("SELECT purpose, ok, error FROM model_calls")
    assert row["purpose"] == "review.clean" and not row["ok"] and "400" in row["error"]


@pytest.mark.asyncio(loop_scope="session")
async def test_mail_extract_continues_even_above_daily_tokens_setting(bound, clean, settings):
    """W1-6 / ref：收信抽取照常调用模型并正常记账。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with bound.acquire() as c:
        await c.execute("INSERT INTO model_calls(purpose, interactive, tokens_in, tokens_out) VALUES ('mail.extract', false, 9000, 0)")
        await c.execute("INSERT INTO mail_accounts(email, refresh_token, scope, connected_by) VALUES ('me@example.com', $1, $2, 'owner:test')", sealer.seal("rt"), mail.SCOPE)
        await c.execute("""INSERT INTO mail_messages(id, account, received_at, sender_domain, sender, subject, body, status)
                           VALUES ('m1', 'me@example.com', $1, 'apple.com', $2, $3, $4, 'new')""",
                        datetime.now(timezone.utc) - timedelta(hours=1), sealer.seal("Apple"), sealer.seal("ご注文"), sealer.seal("合計 ¥1000"))
    t = _gateway('{"items": [{"i": 0, "kind": "order", "summary": "Apple 订单 ¥1000"}]}')
    out = await mail.extract(bound, sealer, CFG, transport=t)
    assert len(t.calls) == 1 and out["failed"] == 0 and out["done"] == 1


def test_public_text_strips_think_tags_but_keeps_english_technical_prose():
    assert llm.public_text("<think>internal plan</think>\n最终结论：we should check Analysis: API status.") == "最终结论：we should check Analysis: API status."
    assert llm.public_text("The user wants the top three categories, we should call the digest tool") == "The user wants the top three categories, we should call the digest tool"
    assert llm.public_text("示例代码：`</thinking>` 留在代码块里") == "示例代码：`</thinking>` 留在代码块里"


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["anthropic", "openai"])
async def test_prompt_cache_counts_towards_total_input_once(kind, monkeypatch):
    recorded = []

    async def record(_purpose, _interactive, _model, tokens_in, tokens_out, _ok, _error, **kwargs):
        recorded.append((tokens_in, tokens_out, kwargs["cache_read_tokens"], kwargs["cache_write_tokens"]))

    monkeypatch.setattr(llm, "_record", record)

    def handler(req):
        if kind == "anthropic":
            assert req.url.path.endswith("/messages")
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, text=(
                'data: {"type":"message_start","message":{"usage":{"input_tokens":100,'
                '"cache_read_input_tokens":900,"cache_creation_input_tokens":200}}}\n\n'
                'data: {"type":"message_delta","usage":{"output_tokens":10}}\n\n'
                'data: {"type":"message_stop"}\n\n'
            ))
        assert req.url.path.endswith("/chat/completions")
        return httpx.Response(200, json={
            "choices": [{"message": {"content": "好"}}],
            "usage": {"prompt_tokens": 1200, "completion_tokens": 10,
                      "prompt_tokens_details": {"cached_tokens": 900, "cache_write_tokens": 200}},
        })

    client = LLM(Config(kind, "https://llm.test/v1", "sk", "m", "m", True),
                 transport=httpx.MockTransport(handler), purpose="chat.title")
    try:
        reply = await client.chat("m", "sys", [{"role": "user", "content": "你好"}], [])
    finally:
        await client.aclose()
    assert reply.tokens_in + reply.tokens_out == 1210
    assert reply.cache_read_tokens / reply.tokens_in == 0.75
    assert recorded == [(1200, 10, 900, 200)]


@pytest.mark.asyncio(loop_scope="session")
async def test_chat_defaults_to_sse_streaming_and_parses_usage_without_on_text(bound, clean):
    """默认所有 LLM.chat 都走 SSE 流式通道（无需调用方手传 _stream_noop），避免长思考触发代理 100s 524 超时。"""
    import json

    seen_bodies = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen_bodies.append(json.loads(req.content))
        sse = "\n\n".join([
            'data: {"choices":[{"index":0,"delta":{"reasoning_content":"先想一下"}}]}',
            'data: {"choices":[{"index":0,"delta":{"content":"{\\"items\\": []}"}}]}',
            'data: {"choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}',
            'data: {"choices":[],"usage":{"prompt_tokens":32000,"completion_tokens":180}}',
            'data: [DONE]',
        ]) + "\n\n"
        return httpx.Response(200, headers={"content-type": "text/event-stream; charset=utf-8"}, text=sse)

    client = LLM(CFG, transport=httpx.MockTransport(handler), purpose="insight.propose")
    try:
        reply = await client.chat("m", "sys", [{"role": "user", "content": "长材料"}], [])
    finally:
        await client.aclose()
    assert seen_bodies[0]["stream"] is True
    assert seen_bodies[0]["stream_options"] == {"include_usage": True}
    assert reply.text == '{"items": []}' and reply.tokens_in == 32000 and reply.tokens_out == 180 and reply.finish == "stop"
    async with bound.acquire() as c:
        row = await c.fetchrow("SELECT purpose, ok, tokens_in, tokens_out FROM model_calls ORDER BY id DESC LIMIT 1")
    assert row["purpose"] == "insight.propose" and row["ok"] and row["tokens_in"] == 32000 and row["tokens_out"] == 180


@pytest.mark.asyncio(loop_scope="session")
async def test_gateway_524_html_is_sanitized_in_error_and_ops_health_and_522_retries(bound, clean, monkeypatch):
    """Cloudflare 524 HTML 错误页收成可读中文且不泄入故障表/model_calls；520/522 临时边缘错误自动重试。"""
    monkeypatch.setattr(llm, "backoff", lambda _attempt: 0.0)
    cf_html = (
        '<!DOCTYPE html>\n<!--[if lt IE 7]> <html class="no-js ie6 oldie" lang="en-US"> <![endif]-->\n'
        '<title>524: A timeout occurred</title><body>Cloudflare</body></html>'
    )
    calls_524 = 0

    def handler_524(_req: httpx.Request) -> httpx.Response:
        nonlocal calls_524
        calls_524 += 1
        return httpx.Response(524, headers={"content-type": "text/html"}, text=cf_html)

    client = LLM(CFG, transport=httpx.MockTransport(handler_524), purpose="insight.propose")
    try:
        for _ in range(2):
            with pytest.raises(llm.LLMError) as exc_info:
                await client.chat("m", "s", [{"role": "user", "content": "x"}], [])
            assert str(exc_info.value) == "网关返回 524（上游响应超时）"
            assert "<!DOCTYPE" not in str(exc_info.value) and "<html" not in str(exc_info.value)
    finally:
        await client.aclose()
    # 524 已等待 100s，不在单次调用内 3 连重试浪费 300s；但仍计入网关故障并按阈值打开
    assert calls_524 == 2
    async with bound.acquire() as c:
        oh = await ops_health.get(c, "model")
        mc = await c.fetchrow("SELECT error FROM model_calls ORDER BY id DESC LIMIT 1")
    assert oh is not None and oh["open"] is True and oh["last_error"] == "网关返回 524（上游响应超时）"
    assert mc["error"] == "网关返回 524（上游响应超时）"

    # Cloudflare 522 边缘连接超时自动重试并在下一次成功时清掉故障
    calls_522 = 0

    def handler_522(_req: httpx.Request) -> httpx.Response:
        nonlocal calls_522
        calls_522 += 1
        if calls_522 == 1:
            return httpx.Response(522, headers={"content-type": "text/html"}, text="<html>Connection timed out</html>")
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": "恢复了"}, "finish_reason": "stop"}],
                                         "usage": {"prompt_tokens": 5, "completion_tokens": 2}})

    client2 = LLM(CFG, transport=httpx.MockTransport(handler_522), purpose="insight.propose")
    try:
        reply = await client2.chat("m", "s", [{"role": "user", "content": "x"}], [])
    finally:
        await client2.aclose()
    assert calls_522 == 2 and reply.text == "恢复了"
    async with bound.acquire() as c:
        oh2 = await ops_health.get(c, "model")
    assert oh2 is not None and oh2["ok"] is True and oh2["open"] is False
