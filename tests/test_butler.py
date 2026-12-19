"""模型网关（brain/llm.py）、确认卡与可逆动作（confirm_cards / card_actions）、极简 WSL 桥接运行时（chat_bridge_runtime）核心测试。"""

from __future__ import annotations

import json
from datetime import date, datetime, time
from zoneinfo import ZoneInfo

import httpx
import pytest
from pydantic import SecretStr

from hakoniwa import card_actions as actions, chat_bridge_runtime as runtime, confirm_cards as items, nijika_bridge, server
from hakoniwa.brain import schedule
from hakoniwa.brain.llm import LLM, Config, load_config, public_config, save_config
from hakoniwa.chat_bridge_runtime import Brain, get_prefs, resolve_intent, set_prefs
from hakoniwa.loop import LoopClient
from hakoniwa.nenrin import NenrinClient
from hakoniwa.seal import Sealer

from fakes import FakeHub, FakeNenrin, CARD, ASK, pull_feed  # noqa: F401

TZ = ZoneInfo("Asia/Tokyo")
TODAY = date(2026, 11, 8)  # 周日


class FakeLLM:
    """按剧本回话：一步是一串工具调用 [(名字, 参数)]，或者一句最终回复。"""

    def __init__(self, script=(), fail=0):
        self.script = list(script)
        self.requests: list[dict] = []
        self.fail = fail

    def handler(self, req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "m-fast"}, {"id": "m-deep"}]})
        if self.fail:
            self.fail -= 1
            return httpx.Response(503, json={"error": "busy"})
        body = json.loads(req.content)
        sys_msg = next((str(m.get("content") or "") for m in (body.get("messages") or []) if m.get("role") == "system"), "")
        if "5-word-or-less" in sys_msg or "自然简洁的标题" in sys_msg:
            return httpx.Response(
                200,
                json={"choices": [{"message": {"role": "assistant", "content": "测试标题"}, "finish_reason": "stop"}],
                      "usage": {"prompt_tokens": 8, "completion_tokens": 2}},
            )
        self.requests.append(body)
        step = self.script.pop(0) if self.script else "完了"
        finish = "stop"
        if isinstance(step, dict):
            msg, finish = {"role": "assistant", "content": ""}, step["empty"]
        elif isinstance(step, str):
            msg = {"role": "assistant", "content": step}
        else:
            msg = {"role": "assistant", "content": "", "tool_calls": [
                {"id": f"c{len(self.requests)}_{i}", "type": "function", "function": {"name": n, "arguments": json.dumps(a, ensure_ascii=False)}}
                for i, (n, a) in enumerate(step)]}
        return httpx.Response(200, json={"choices": [{"message": msg, "finish_reason": finish}], "usage": {"prompt_tokens": 100, "completion_tokens": 20}})

    def tool_result(self, request_index: int) -> str:
        return self.requests[request_index]["messages"][-1]["content"]


async def make_brain(pool, settings, llm: FakeLLM, fake: FakeNenrin | None = None, hub: FakeHub | None = None, today=TODAY, clock=time(8, 5)):
    fake = fake or FakeNenrin()
    sealer = Sealer(settings.seal_key.get_secret_value())
    s = settings.model_copy(update={"loop_url": "http://hub.test", "loop_source_key": SecretStr("src"), "loop_channel_key": SecretStr("ch")}) if hub else settings
    lp = LoopClient(s, transport=httpx.MockTransport(hub.handler)) if hub else None
    b = Brain(pool, sealer, NenrinClient(s, transport=httpx.MockTransport(fake.handler)), lp, s,
              lambda: today, lambda: datetime.combine(today, clock, TZ), transport=httpx.MockTransport(llm.handler))
    async with pool.acquire() as c:
        await save_config(c, sealer, {"base_url": "https://llm.test/v1", "api_key": "sk-test-1234", "model_deep": "m-deep", "model_fast": "m-fast", "enabled": True}, "owner:test")
    return b, fake


OWNER = server.Principal("owner", "test", frozenset({"read", "write", "sealed"}), via="dev")


@pytest.mark.asyncio
async def test_openai_tool_calls_and_max_tokens_fallback():
    seen = []

    def handler(req):
        body = json.loads(req.content)
        seen.append(body)
        if "max_tokens" in body:
            return httpx.Response(400, json={"error": {"message": "Unsupported parameter: 'max_tokens'. Use 'max_completion_tokens' instead."}})
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": None, "tool_calls": [
            {"id": "x1", "type": "function", "function": {"name": "overview", "arguments": "{}"}}]}}], "usage": {"prompt_tokens": 7, "completion_tokens": 3}})

    llm = LLM(Config("openai", "https://gw.test/v1", "sk", "deep", "", True), transport=httpx.MockTransport(handler))
    r = await llm.chat("deep", "sys", [{"role": "user", "content": "hi"}], [{"name": "overview", "description": "d", "parameters": {"type": "object", "properties": {}}}])
    assert [c.name for c in r.tool_calls] == ["overview"] and r.tokens_in == 7
    assert "max_completion_tokens" in seen[-1]
    await llm.chat("deep", "sys", [], [])
    assert "max_tokens" not in seen[-1]
    await llm.aclose()


@pytest.mark.asyncio
async def test_anthropic_translation():
    seen = []

    def handler(req):
        seen.append(json.loads(req.content))
        assert req.headers["x-api-key"] == "sk-ant" and req.url.path.endswith("/messages")
        return httpx.Response(200, json={"content": [{"type": "text", "text": "看一下"}, {"type": "tool_use", "id": "tu1", "name": "hk_list", "input": {"collection": "people"}}],
                                         "usage": {"input_tokens": 11, "output_tokens": 4}})

    llm = LLM(Config("anthropic", "https://api.test/v1", "sk-ant", "claude", "", True), transport=httpx.MockTransport(handler))
    r = await llm.chat("claude", "sys", [{"role": "user", "content": "谁"}], [{"name": "hk_list", "description": "d", "parameters": {"type": "object", "properties": {}}}])
    assert r.tool_calls[0].args == {"collection": "people"} and r.text == "看一下" and r.tokens_out == 4
    await llm.aclose()


@pytest.mark.asyncio(loop_scope="session")
async def test_llm_config_roundtrip_and_prefs(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        await save_config(c, sealer, {"base_url": "https://gw.test/v1", "api_key": "sk-secret-9999", "model_deep": "m-deep", "model_fast": "m-fast", "enabled": True}, "owner:test")
        cfg = await load_config(c, sealer)
        pub = public_config(cfg)
        assert cfg.ready and pub["has_key"] and "sk-secret" not in json.dumps(pub)
        prefs = await get_prefs(c)
        assert prefs["schedule"] is True and "daily_tokens" not in prefs
        await set_prefs(c, {"schedule": False, "tell_morning": False}, "owner:test")
        prefs2 = await get_prefs(c)
        assert prefs2["schedule"] is False and prefs2["tell_morning"] is False


@pytest.mark.asyncio(loop_scope="session")
async def test_confirm_cards_decide_execute_and_undo(pool, clean, settings):
    brain, _ = await make_brain(pool, settings, FakeLLM())
    env = brain.env()
    async with pool.acquire() as c:
        action = actions.parse({"type": "add", "collection": "people", "data": {"name": "山田凉", "relation": "朋友", "note": "贝斯手"}})
        iid = await items.create(
            c, env.sealer, run_id=None, key="add:ryo", mode="suggested", kind="记录",
            title="记下山田凉", why="乐队贝斯手", action=action, status="open",
        )
        pend = await items.pending(c, env.sealer, TODAY)
        assert any(p["id"] == iid for p in pend)

        accepted = await items.decide(c, env, iid, "accept", OWNER)
        assert accepted["status"] == "accepted" and accepted["can_undo"] is True
        assert await c.fetchval("SELECT count(*) FROM people WHERE name='山田凉'") == 1

        undone = await items.undo(c, env, iid, OWNER)
        assert undone["status"] == "undone"
        assert await c.fetchval("SELECT count(*) FROM people WHERE name='山田凉'") == 0


@pytest.mark.asyncio(loop_scope="session")
async def test_chat_bridge_runtime_enqueues_and_cancels(pool, clean, settings):
    brain, _ = await make_brain(pool, settings, FakeLLM())
    run_id = await brain.start("ask", "owner", "今天过得怎么样")
    res = await brain.result(run_id)
    assert res is not None and res["status"] == "running" and res["model"] == "hermes-nijika"
    assert res["display_input"] == "今天过得怎么样"

    async with pool.acquire() as c:
        row = await c.fetchrow("SELECT task_kind, bridge_status FROM nijika_inbox WHERE run_id=$1", run_id)
        assert row is not None and row["task_kind"] == "user_chat" and row["bridge_status"] == "pending"

    stopped = await brain.cancel(run_id)
    assert stopped is True
    res2 = await brain.result(run_id)
    assert res2 is not None and res2["status"] == "cancelled"


@pytest.mark.asyncio(loop_scope="session")
async def test_resolve_intent_and_schedule_slot(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        out = await resolve_intent(c, sealer, {"kind": "triage_chat"}, TODAY)
        assert out["text"].startswith("【意图】聊聊待办\n") and out["depth"] == "deep"
    assert schedule.slot("morning", datetime(2026, 11, 8, 8, 30, tzinfo=TZ)) == "2026-11-08"
    assert schedule.slot("day_close", datetime(2026, 11, 8, 0, 35, tzinfo=TZ)) == "2026-11-07"
    assert len(schedule.plan()) >= 5
