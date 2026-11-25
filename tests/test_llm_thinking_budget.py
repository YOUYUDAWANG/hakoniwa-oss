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
    assert (await client.chat("m", "s", [{"role": "user", "content": "x"}], [], max_tokens=48)).text == "好"
    assert seen == [1]
