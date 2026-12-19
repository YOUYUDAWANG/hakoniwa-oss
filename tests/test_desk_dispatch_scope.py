"""Actual front lane from page scope to read-only dispatch status; no model or worker."""
from types import SimpleNamespace

import pytest

from hakoniwa import bg_control_tool, bg_recall, nijika_bridge, plain_chat
from test_bg_control import HER
from test_bubble_scope import _claim, _online
from test_butler import FakeLLM, OWNER, make_brain
from test_dispatch_recall import _item, _turn


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("selected", ["legacy", "explicit", "unlinked", "page", "overview"])
async def test_real_claim_resolves_exact_card_before_history_window(pool, clean, settings, monkeypatch, selected):
    gateway = FakeLLM()
    brain, _ = await make_brain(pool, settings, gateway)
    await _online(pool, brain)
    seal = brain.sealer
    st = SimpleNamespace(sealer=seal, pool=pool, settings=settings)
    async with pool.acquire() as c:
        tid = await c.fetchval("INSERT INTO chat_threads DEFAULT VALUES RETURNING id")
        mid, rid = await _turn(c, seal, tid, "合成原件")
        first = await _item(c, seal, rid, "first")
        twin = await _item(c, seal, rid, "twin")
        other_mid, other_run = await _turn(c, seal, tid, "合成另一件")
        other = await _item(c, seal, other_run, "other")
        item = await _item(c, seal, None, "unlinked") if selected == "unlinked" else first
        text = "上次那件事后来呢"
        current = await c.fetchval("""INSERT INTO chat_messages(thread_id,parent_id,role,speaker,parts,status)
                VALUES ($1,(SELECT max(id) FROM chat_messages WHERE thread_id=$1),'user','user',$2,'done')
                RETURNING id""", tid, plain_chat._seal_parts(seal, [{"type":"text", "text":text}]))
    obj = "" if selected == "page" else f"item:{item}"
    focus = {"title": "同名研究"}
    if selected == "explicit":
        focus.update(kind="butler_item", id=obj)
    if selected == "overview":
        focus.update(kind="desk_overview")
    ctx = await plain_chat._extra({"scope":{"area":"desk","object":obj}, "focus":focus}, OWNER)
    ctx.update(chat_thread_id=tid, origin_message_id=current)
    run, _, _ = await brain._begin_full("ask", "owner", text, None, context=ctx)
    task = await _claim(pool, brain)
    assert task["run_id"] == run and task["context"]["chat_scope"] == ctx["chat_scope"]
    monkeypatch.setattr(nijika_bridge, "current_mcp_turn_meta",
                        lambda: {"run_id":run, "task_id":task["task_id"], "lane":"chat"})

    async def lookup(**kw):
        return await bg_control_tool.control_op(st, HER, op="status", task_id=0, **kw)

    if selected in ("page", "overview"):
        assert (await lookup())["match"] == "ambiguous"
    elif selected == "unlinked":
        for source in ("", "dispatch"):
            assert (await lookup(source=source, query="同名研究"))["match"] == "not_found"
            # An independent original message is a selector. An unbound card
            # neither blocks that lookup nor chooses one of its sibling jobs.
            explicit = await lookup(source=source, origin_message_id=other_mid)
            assert explicit["match"] == "unique" and explicit["item_id"] == other
            multiple = await lookup(source=source, origin_message_id=mid)
            assert multiple["match"] == "ambiguous"
            assert {c["item_id"] for c in multiple["choices"]} == {first, twin}
    else:
        monkeypatch.setattr(bg_recall, "_SCAN_BUDGET", 1)
        for args in ({}, {"query":"同名研究"}, {"origin_message_id":mid, "source":"dispatch"}):
            result = await lookup(**args)
            assert result["match"] == "unique" and result["item_id"] == first, result
        assert (await lookup(query="合成另一件"))["match"] == "not_found"
        assert (await lookup(origin_message_id=other_mid))["item_id"] == other
    assert not gateway.requests
