"""Synthetic ordinary chat widget round trips with no real provider."""
import asyncio

import pytest

from hakoniwa import chat_interact, plain_chat, server
from test_plain_chat import Gateway, chat_clean, new_thread, read, running, started, turn, use_fake_brain


async def choose(ac, fake, pool, card, option):
    tid = await new_thread(ac)
    events = await turn(ac, fake, tid, "选择资料的处理范围。", "请选择卡片。")
    mid = next(e["message"]["id"] for _, kind, e in events if kind == "done")
    async with pool.acquire() as conn:
        await conn.execute("UPDATE chat_messages SET parts=$2 WHERE id=$1", mid,
                           plain_chat._seal_parts(server.state.sealer, [card]))
    n = len(fake.starts) + 1
    work = asyncio.create_task(ac.post(f"/api/chat/messages/{mid}/widget",
                                      json={"widget_id": card["id"], "value": option["value"]}))
    try:
        start_signal = asyncio.create_task(started(fake, n))
        finished, _ = await asyncio.wait((work, start_signal), return_when=asyncio.FIRST_COMPLETED)
        if work in finished:
            result = await work
            assert result.status_code == 200, result.text
        run = await start_signal
        fake.finish(run["run"], answer="已记录选择。")
        await read(work)
        loaded = await ac.get(f"/api/chat/threads/{tid}")
        assert loaded.status_code == 200
        saved = next(m for m in loaded.json()["messages"] if m["id"] == mid)
        receipt = next(part for part in saved["parts"] if part.get("id") == card["id"])
        assert receipt["state"] == "answered"
        if option.get("description"):
            assert option["description"] in receipt["chosen"]
        return run["text"]
    finally:
        for job in (work, start_signal):
            if not job.done():
                job.cancel()
                await asyncio.gather(job, return_exceptions=True)


@pytest.mark.asyncio(loop_scope="session")
async def test_displayed_duplicate_long_id_is_selectable(pool, chat_clean, settings, monkeypatch):
    # The published card canonicalizes two shared long values to distinct IDs.
    label = "范围" * 80
    card = chat_interact.build_widget_card(prompt="处理范围", options=[
        {"label": "只查资料", "value": label},
        {"label": "保存本地摘要", "value": label},
    ], allow_custom=False)
    assert card["options"][0]["value"] != card["options"][1]["value"]
    async with running(settings, monkeypatch, Gateway()) as ac:
        text = await choose(ac, use_fake_brain(monkeypatch), pool, card, card["options"][1])
    assert "保存本地摘要" in text and "只查资料" not in text


@pytest.mark.asyncio(loop_scope="session")
async def test_same_caption_uses_visible_selected_description_not_only_hidden_value_prefix(pool, chat_clean, settings, monkeypatch):
    value = "层" * 85
    card = chat_interact.build_widget_card(prompt="请明确这次操作的处理范围，然后沿用原来的任务约束，只处理本次指定的事项。" * 2 + "对象是海港书展", options=[
        {"label": "这一项", "description": "只查资料，不发送", "value": value + "A"},
        {"label": "这一项", "description": "仅将摘要保存至本地", "value": value + "B"},
    ], allow_custom=False)
    async with running(settings, monkeypatch, Gateway()) as ac:
        fake = use_fake_brain(monkeypatch)
        a = await choose(ac, fake, pool, card, card["options"][0])
        b = await choose(ac, fake, pool, card, card["options"][1])
    assert "只查资料，不发送" in a and "仅将摘要保存至本地" not in a
    assert "仅将摘要保存至本地" in b and "只查资料，不发送" not in b
    assert "对象是海港书展" in a and "对象是海港书展" in b
    assert value not in a and value not in b
    assert a != b
