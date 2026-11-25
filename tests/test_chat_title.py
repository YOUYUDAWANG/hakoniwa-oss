"""会话 LLM 标题：LibreChat titleConvo 风格（sanitize + 写入 chat_title + 新 root 并行生成）。"""

from __future__ import annotations

import asyncio
import json
from datetime import date

import httpx
import pytest

from hakoniwa import chat_title
from hakoniwa.brain.llm import load_config, save_config
from hakoniwa.seal import Sealer

from test_butler import FakeLLM, make_brain

TODAY = date(2026, 11, 14)


def test_sanitize_title_strips_noise():
    assert chat_title.sanitize_title('  "下周日程安排"  ') == "下周日程安排"
    assert chat_title.sanitize_title("## 帮我看看账本\nextra") == "帮我看看账本"
    assert chat_title.sanitize_title("Title") == ""
    assert chat_title.sanitize_title("") == ""
    assert len(chat_title.sanitize_title("长" * 100)) == chat_title.MAX_TITLE


class TitleAwareLLM(FakeLLM):
    """按 system 提示区分标题调用与对话调用，避免并行抢剧本。"""

    def handler(self, req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "m-fast"}, {"id": "m-deep"}]})
        body = json.loads(req.content)
        self.requests.append(body)
        sys = ""
        for m in body.get("messages") or []:
            if m.get("role") == "system":
                sys = str(m.get("content") or "")
                break
        if "起一个自然简洁的标题" in sys or "标题" in sys:
            msg = {"role": "assistant", "content": "esc关掉浮层"}
        else:
            msg = {"role": "assistant", "content": "好的，我记下了"}
        return httpx.Response(
            200,
            json={"choices": [{"message": msg, "finish_reason": "stop"}],
                  "usage": {"prompt_tokens": 20, "completion_tokens": 8}},
        )


@pytest.mark.asyncio(loop_scope="session")
async def test_generate_title_uses_fast_model(pool, settings, clean):
    # 不用 FakeLLM：它对标题提示有旁路，这里要验真实请求内容
    seen: list[dict] = []

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        seen.append(body)
        return httpx.Response(
            200,
            json={"choices": [{"message": {"role": "assistant", "content": "本月账本核对"}, "finish_reason": "stop"}],
                  "usage": {"prompt_tokens": 20, "completion_tokens": 6}},
        )

    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        await save_config(c, sealer, {
            "api_key": "sk-test", "model_deep": "m-deep", "model_fast": "m-fast", "enabled": True,
        }, "owner:test")
        cfg = await load_config(c, sealer)
    title = await chat_title.generate_title(
        user_text="帮我看看 10 月账本对不对，有几笔不知道是什么",
        cfg=cfg,
        transport=httpx.MockTransport(handler),
    )
    assert title == "本月账本核对"
    assert seen, "应打过模型"
    body = seen[0]
    assert body["model"] == "m-deep"
    assert body["max_tokens"] == 2048
    assert "标题" in body["messages"][0]["content"]
    assert "账本" in body["messages"][1]["content"]


@pytest.mark.asyncio(loop_scope="session")
async def test_generate_and_store_skips_existing(pool, settings, clean):
    llm = FakeLLM(script=["不该出现的标题"])
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        await save_config(c, sealer, {
            "api_key": "sk-test", "model_deep": "m-deep", "model_fast": "m-fast", "enabled": True,
        }, "owner:test")
        await chat_title.save_title(c, sealer, 42, "用户手改名")
    got = await chat_title.generate_and_store(
        pool, sealer, 42, "随便说一句",
        transport=httpx.MockTransport(llm.handler),
    )
    assert got == "用户手改名"
    assert not llm.requests  # 已有标题不调模型


@pytest.mark.asyncio(loop_scope="session")
async def test_start_new_root_kicks_llm_title(pool, settings, clean):
    """新开对话（thread_id=None）时并行生成标题，写入 chat_title:{run}。"""
    llm = TitleAwareLLM()
    brain, _ = await make_brain(pool, settings, llm)
    run_id = await brain.start("ask", "owner", "我希望 esc 键能关掉这个浮层")
    title = ""
    for _ in range(60):
        title = brain.generated_titles.get(run_id) or ""
        if not title:
            async with pool.acquire() as c:
                title = await chat_title.existing_title(c, brain.sealer, run_id)
            if title:
                brain.generated_titles[run_id] = title
        if title:
            break
        await asyncio.sleep(0.05)
    assert title == "esc关掉浮层"
    assert any("标题" in (r.get("messages") or [{}])[0].get("content", "") for r in llm.requests)
    res = await brain.result(run_id)
    assert res and res.get("thread_title") == "esc关掉浮层"


@pytest.mark.asyncio(loop_scope="session")
async def test_followup_does_not_retitle(pool, settings, clean):
    """续聊（有 thread_id）不另起标题。"""
    llm = TitleAwareLLM()
    brain, _ = await make_brain(pool, settings, llm)
    root = await brain.start("ask", "owner", "先记一件事：下周要交报告")
    # 等标题落地
    for _ in range(60):
        async with pool.acquire() as c:
            if await chat_title.existing_title(c, brain.sealer, root):
                break
        await asyncio.sleep(0.05)
    title_calls_before = sum(
        1 for r in llm.requests
        if "起一个自然简洁的标题" in ((r.get("messages") or [{}])[0].get("content") or "")
    )
    await brain.start("ask", "owner", "补充一下：下周五之前", thread_id=root)
    await asyncio.sleep(0.2)
    title_calls_after = sum(
        1 for r in llm.requests
        if "起一个自然简洁的标题" in ((r.get("messages") or [{}])[0].get("content") or "")
    )
    assert title_calls_after == title_calls_before
