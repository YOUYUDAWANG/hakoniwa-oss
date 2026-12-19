"""网关上的模型先思考，思考也算输出额度：额度小时正文是空的（2026-11-15 实测 claude-sonnet-5-5：
max_tokens=4096、reasoning_tokens=4096、content=""、finish_reason=length）。客户端加大额度再要一次。"""

from __future__ import annotations

import json

import httpx
import pytest

from hakoniwa.brain import llm


def _cfg() -> llm.Config:
    return llm.Config(kind="openai", base_url="https://gw.test/v1", api_key="k", model_deep="m", model_fast="m",
                      model_image="", enabled=True)


@pytest.mark.asyncio
async def test_empty_reply_cut_by_thinking_is_retried_with_a_bigger_budget() -> None:
    seen: list[int] = []

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        budget = body.get("max_tokens") or body.get("max_completion_tokens")
        seen.append(budget)
        if budget < 16000:
            msg, finish = {"role": "assistant", "content": "", "reasoning_content": ""}, "length"
        else:
            msg, finish = {"role": "assistant", "content": "{\"ok\": true}"}, "stop"
        return httpx.Response(200, json={"choices": [{"index": 0, "message": msg, "finish_reason": finish}],
                                         "usage": {"prompt_tokens": 10, "completion_tokens": budget}})

    client = llm.LLM(_cfg(), transport=httpx.MockTransport(handler))
    reply = await client.chat("m", "只输出 JSON", [{"role": "user", "content": "x"}], [], max_tokens=800)
    assert reply.text == "{\"ok\": true}"
    assert seen == [800, 16000]


@pytest.mark.asyncio
async def test_normal_short_reply_is_not_retried() -> None:
    seen: list[int] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(1)
        return httpx.Response(200, json={"choices": [{"index": 0, "message": {"role": "assistant", "content": "好"}, "finish_reason": "stop"}],
                                         "usage": {"prompt_tokens": 1, "completion_tokens": 1}})

    client = llm.LLM(_cfg(), transport=httpx.MockTransport(handler))
    rep = await client.chat("m", "s", [{"role": "user", "content": "x"}], [], max_tokens=48)
    assert rep.text == "好" and rep.raw_anomalies == ()
    assert seen == [1]


@pytest.mark.asyncio
async def test_truncated_nonempty_reply_exposes_raw_anomaly() -> None:
    def handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={
            "choices": [{"index": 0, "message": {"role": "assistant", "content": "半截输出"}, "finish_reason": "length"}],
            "usage": {"prompt_tokens": 5, "completion_tokens": 48},
        })

    client = llm.LLM(_cfg(), transport=httpx.MockTransport(handler))
    rep = await client.chat("m", "s", [{"role": "user", "content": "x"}], [], max_tokens=48)
    assert rep.text == "半截输出" and rep.truncated is True and "truncated_length" in rep.raw_anomalies


@pytest.mark.asyncio
async def test_stalled_sse_keepalive_hits_wall_clock_timeout_and_fails_over() -> None:
    import anyio

    class StalledKeepaliveStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            for _ in range(50):
                yield b": keepalive\n\n"
                await anyio.sleep(0.02)

    tried: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        model = body["model"]
        tried.append(model)
        if model == "m-stalled":
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                stream=StalledKeepaliveStream(),
            )
        return httpx.Response(
            200,
            json={
                "choices": [{"index": 0, "message": {"role": "assistant", "content": "fallback ok"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 3, "completion_tokens": 2},
            },
        )

    client = llm.LLM(_cfg(), transport=httpx.MockTransport(handler), timeout=0.08)
    rep = await client.chat(
        "m-stalled",
        "s",
        [{"role": "user", "content": "x"}],
        [],
        max_tokens=48,
        fallback_models=["m-backup"],
    )
    assert rep.text == "fallback ok"
    assert rep.served_model == "m-backup"
    assert tried == ["m-stalled", "m-backup"]
