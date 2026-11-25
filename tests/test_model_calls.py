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
    assert "不含助手" in u["scope_note"]


@pytest.mark.asyncio(loop_scope="session")
async def test_budget_is_observability_only_and_never_blocks_calls(bound, clean):
    """W1-6：取消每日预算硬阻断（用户 ），model_calls 仅做观测记账，不拒调模型。"""
    async with bound.acquire() as c:
        await _cap(c, 1)
        await c.execute("INSERT INTO model_calls(purpose, interactive, tokens_in, tokens_out) VALUES ('mail.extract', false, 7000, 1000)")
    t = _gateway()
    bg_reply = await LLM(CFG, transport=t, purpose="mail.extract").chat("m", "sys", [{"role": "user", "content": "x"}], [])
    user_reply = await LLM(CFG, transport=t, purpose="nexts.draft").chat("m", "sys", [{"role": "user", "content": "x"}], [])
    assert bg_reply.text == "好" and user_reply.text == "好" and len(t.calls) == 2
    async with bound.acquire() as c:
        refused = await c.fetchrow("SELECT purpose, ok, error FROM model_calls WHERE NOT ok")
        u = await llm.usage(c)
        await _cap(c, None)
    assert refused is None
    assert u["today"]["runs"] == 3 and u["daily_tokens"] == 1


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
    """W1-6：即使 settings 里留有极小的 daily_tokens，收信抽取仍照常调用模型并正常记账。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with bound.acquire() as c:
        await _cap(c, 1)
        await c.execute("INSERT INTO model_calls(purpose, interactive, tokens_in, tokens_out) VALUES ('mail.extract', false, 9000, 0)")
        await c.execute("INSERT INTO mail_accounts(email, refresh_token, scope, connected_by) VALUES ('me@example.com', $1, $2, 'owner:test')", sealer.seal("rt"), mail.SCOPE)
        await c.execute("""INSERT INTO mail_messages(id, account, received_at, sender_domain, sender, subject, body, status)
                           VALUES ('m1', 'me@example.com', $1, 'apple.com', $2, $3, $4, 'new')""",
                        datetime.now(timezone.utc) - timedelta(hours=1), sealer.seal("Apple"), sealer.seal("ご注文"), sealer.seal("合計 ¥1000"))
    t = _gateway('{"items": [{"i": 0, "kind": "order", "summary": "Apple 订单 ¥1000"}]}')
    out = await mail.extract(bound, sealer, CFG, transport=t)
    async with bound.acquire() as c:
        await _cap(c, None)
    assert len(t.calls) == 1 and out["failed"] == 0 and out["done"] == 1


def test_public_text_strips_think_tags_but_keeps_english_technical_prose():
    assert llm.public_text("<think>internal plan</think>\n最终结论：we should check Analysis: API status.") == "最终结论：we should check Analysis: API status."
    assert llm.public_text("The user wants the top three categories, we should call the digest tool") == "The user wants the top three categories, we should call the digest tool"
    assert llm.public_text("示例代码：`</thinking>` 留在代码块里") == "示例代码：`</thinking>` 留在代码块里"
