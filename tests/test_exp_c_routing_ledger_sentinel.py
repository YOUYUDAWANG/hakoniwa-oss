"""实验 C 回归测试：可见输出前自动切备、全生态缓存/WSL 统一账本与机器采样入库。"""

from __future__ import annotations

import json

import httpx
import pytest

from hakoniwa import events, nijika_bridge, ops_health
from hakoniwa.brain import llm
from hakoniwa.brain.llm import Config, LLM, LLMError
from hakoniwa.seal import Sealer


@pytest.fixture
def bound(pool):
    ops_health.bind_pool(pool)
    yield pool
    ops_health.bind_pool(None)


@pytest.mark.asyncio(loop_scope="session")
async def test_fallback_switches_before_visible_output_and_records_cache(bound, clean, monkeypatch):
    monkeypatch.setattr(llm, "backoff", lambda _attempt: 0.0)
    seen_models: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        seen_models.append(body["model"])
        if body["model"] == "primary-m":
            return httpx.Response(503, text="upstream overloaded")
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"role": "assistant", "content": "备选模型接住"}, "finish_reason": "stop"}],
                "usage": {
                    "prompt_tokens": 1000,
                    "completion_tokens": 200,
                    "prompt_tokens_details": {"cached_tokens": 750},
                },
            },
        )

    cfg = Config("openai", "https://gw.test/v1", "sk", "primary-m", "backup-m", True, fallbacks="backup-m")
    client = LLM(cfg, transport=httpx.MockTransport(handler), purpose="insight.propose")
    try:
        reply = await client.chat("primary-m", "sys", [{"role": "user", "content": "hi"}], [])
    finally:
        await client.aclose()

    assert reply.text == "备选模型接住"
    assert reply.served_model == "backup-m"
    assert reply.cache_read_tokens == 750
    assert seen_models[-1] == "backup-m" and "primary-m" in seen_models

    async with bound.acquire() as c:
        row = await c.fetchrow("SELECT model, tokens_in, tokens_out, cache_read_tokens, source, ok FROM model_calls ORDER BY id DESC LIMIT 1")
        u = await llm.usage(c)
    assert row["model"] == "backup-m" and row["cache_read_tokens"] == 750 and row["source"] == "oci" and row["ok"]
    assert u["today"]["cache_read_tokens"] == 750
    assert u["today"]["cache_hit_rate"] == 0.75
    assert u["today"]["by_source"]["oci"]["tokens"] == 1200


@pytest.mark.asyncio(loop_scope="session")
async def test_fallback_never_switches_after_visible_output_emitted(bound, clean, monkeypatch):
    monkeypatch.setattr(llm, "backoff", lambda _attempt: 0.0)
    seen_models: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        seen_models.append(body["model"])
        # 已吐出可见正文后流意外中断，绝不能悄悄切去备选模型拼接第二段回复
        sse = (
            'data: {"choices":[{"index":0,"delta":{"content":"已经开始回答一半"}}]}\n\n'
            'data: {"error":{"message":"mid-stream disconnect"}}\n\n'
        )
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, text=sse)

    chunks: list[str] = []

    async def on_text(t: str) -> None:
        chunks.append(t)

    cfg = Config("openai", "https://gw.test/v1", "sk", "primary-m", "backup-m", True, fallbacks="backup-m")
    client = LLM(cfg, transport=httpx.MockTransport(handler), purpose="nexts.draft")
    try:
        with pytest.raises(LLMError) as ei:
            await client.chat("primary-m", "sys", [{"role": "user", "content": "hi"}], [], on_text=on_text)
    finally:
        await client.aclose()

    assert ei.value.emitted_visible_output is True
    assert seen_models == ["primary-m"]
    assert any("已经开始回答一半" in c for c in chunks)


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("usage_report", [
    {"tokens_in": 4000, "tokens_out": 500, "cache_read_tokens": 3000, "cache_write_tokens": 200},
    {"tokens_in": 4000, "input_tokens": 800, "output_tokens": 500, "cache_read_input_tokens": 3000, "cache_creation_input_tokens": 200},
    {"input_tokens": 800, "output_tokens": 500, "cache_read_input_tokens": 3000, "cache_creation_input_tokens": 200},
    {"input_tokens": 4000, "output_tokens": 500, "input_tokens_details": {"cached_tokens": 3000, "cache_write_tokens": 200}},
], ids=["bridge-totals", "bridge-and-native", "anthropic", "openai-responses"])
async def test_wsl_complete_task_unified_into_model_calls_ledger(bound, clean, settings, usage_report):
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with bound.acquire() as c:
        task_id = await c.fetchval(
            """INSERT INTO nijika_inbox (sender, content, task_kind, job, bridge_status, payload)
               VALUES ('user', $1, 'user_chat', 'ask', 'claimed', '{}'::jsonb) RETURNING id""",
            sealer.seal("今天怎么样"),
        )
    res = await nijika_bridge.complete_task(
        bound,
        sealer,
        brain=None,
        body={
            "task_id": int(task_id),
            "status": "done",
            "reply": "今天一切顺利。",
            "served_model": "gpt-5.4-codex",
            "usage": usage_report,
        },
    )
    assert res["ok"] is True

    async with bound.acquire() as c:
        row = await c.fetchrow("SELECT purpose, interactive, model, tokens_in, tokens_out, cache_read_tokens, cache_write_tokens, source FROM model_calls ORDER BY id DESC LIMIT 1")
        u = await llm.usage(c)
    assert row["purpose"] == "nijika.chat" and row["interactive"] is True
    assert row["source"] == "wsl" and row["model"] == "gpt-5.4-codex"
    assert row["tokens_in"] == 4000 and row["tokens_out"] == 500
    assert row["cache_read_tokens"] == 3000 and row["cache_write_tokens"] == 200
    assert u["today"]["by_source"]["wsl"]["tokens"] == 4500
    assert u["today"]["by_job"]["虹夏对话"]["tokens"] == 4500
    assert u["today"]["cache_hit_rate"] == 0.75


@pytest.mark.asyncio(loop_scope="session")
async def test_events_machine_metrics_rule_ingests_samples(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        ev = await events.ingest(
            c,
            sealer,
            source="machine",
            kind="metrics",
            external_id="macmini-test-1",
            title="机器负载采样",
            urgency="quiet",
            actor="key:macmini",
            payload={
                "batches": [
                    {
                        "node_id": "macmini",
                        "ok": True,
                        "cpu_pct": 14.5,
                        "mem_pct": 52.0,
                        "mem_used_gb": 8.32,
                        "mem_total_gb": 16.0,
                        "disk_pct": 41.2,
                        "load_1m": 1.12,
                    }
                ]
            },
        )
        env = events.Env(pool=pool, sealer=sealer, settings=settings, today_fn=lambda: __import__("datetime").date(2026, 11, 30))
        out = await events._machine_metrics(env, c, {"payload": {
            "batches": [
                {
                    "node_id": "macmini",
                    "ok": True,
                    "cpu_pct": 14.5,
                    "mem_pct": 52.0,
                    "mem_used_gb": 8.32,
                    "mem_total_gb": 16.0,
                    "disk_pct": 41.2,
                    "load_1m": 1.12,
                }
            ]
        }})
        row = await c.fetchrow("SELECT node_id, cpu_pct, mem_pct FROM machine_samples WHERE node_id = 'macmini' ORDER BY sampled_at DESC LIMIT 1")
    assert ev["id"] > 0
    assert out.status == "routed" and out.routed_to == "machine_samples"
    assert row is not None and float(row["cpu_pct"]) == 14.5 and float(row["mem_pct"]) == 52.0
