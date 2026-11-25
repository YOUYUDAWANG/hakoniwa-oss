import json
from hakoniwa.agent_ui import tool_ui_reference, validated_reference
from hakoniwa.nijika_bridge import _build_bridge_transcript
from hakoniwa.chat_bridge_runtime import extract_tool_log


def test_ui_reference_excludes_code_and_unrelated_tools():
    args = {"op": "create", "slug": "shipping-calc", "code_html": "private", "token": "private"}
    assert tool_ui_reference("hakoniwa_nijika_sanctuary", args) == {"kind": "creation", "id": "shipping-calc"}
    assert tool_ui_reference("terminal", args) is None
    assert tool_ui_reference("hakoniwa_nijika_sanctuary", {**args, "op": "get"}) is None
    assert validated_reference({"kind":"creation", "id":"../../secret"}) is None


def test_page_references_carry_only_page_and_date_never_amounts_or_notes():
    cal = {"type": "schedule_add", "title": "牙医", "date": "2026-11-20", "time": "10:00", "note": "私密备注"}
    assert tool_ui_reference("record", {"key": "k", "action": cal}) == {"kind": "page", "page": "calendar", "date": "2026-11-20"}
    assert tool_ui_reference("record", {"action": {**cal, "date": "明天"}}) == {"kind": "page", "page": "calendar"}
    spend = {"type": "add", "collection": "transactions", "data": {"amount": -4500, "memo": "和示例联系人吃饭"}}
    ref = tool_ui_reference("record", {"action": spend})
    assert ref == {"kind": "page", "page": "ledger"} and "4500" not in json.dumps(ref)
    assert tool_ui_reference("record", {"action": {"type": "batch_update", "collection": "health_metrics", "ids": [1]}}) == {"kind": "page", "page": "rhythm"}
    # 身心记录带 on_date：翻到那一天（）
    health = {"type": "add", "collection": "health_metrics", "data": {"kind": "体重", "value": 62, "on_date": "2026-11-10", "note": "私密"}}
    assert tool_ui_reference("record", {"action": health}) == {"kind": "page", "page": "rhythm", "date": "2026-11-10"}
    assert tool_ui_reference("record", {"action": {"type": "add", "collection": "manual_subscriptions", "data": {"service": "x", "amount": 980}}}) == {"kind": "page", "page": "ledger"}
    # 没有对应页面的集合、会走确认的动作、只读工具都不给指针
    assert tool_ui_reference("record", {"action": {"type": "add", "collection": "people", "data": {"name": "x"}}}) is None
    assert tool_ui_reference("record", {"action": {"type": "nenrin_fact", "project": "p", "text": "t"}}) is None
    assert tool_ui_reference("calendar", {"date": "2026-11-20"}) is None
    assert tool_ui_reference("mcp_hakoniwa_hakoniwa_add", json.dumps({"collection": "transactions", "data": {}})) == {"kind": "page", "page": "ledger"}
    assert validated_reference({"kind": "page", "page": "ledger", "amount": 1}) == {"kind": "page", "page": "ledger"}
    assert validated_reference({"kind": "page", "page": "../etc"}) is None
    assert validated_reference({"kind": "page", "page": "calendar", "date": "x"}) == {"kind": "page", "page": "calendar"}
    assert validated_reference({"kind": "page", "page": "rhythm", "date": "2026-11-10"}) == {"kind": "page", "page": "rhythm", "date": "2026-11-10"}
    # 2026-11-16 整体性：顶栏新页也能作为「去看看」指针
    for page in ("music", "gallery", "cinema", "atelier", "mail", "review", "desk", "talk"):
        assert validated_reference({"kind": "page", "page": page, "secret": 1}) == {"kind": "page", "page": page}
    # ：自留地 / 经营 / 屏幕等也要认；slug、work_id 安全指针保留
    assert validated_reference({"kind": "page", "page": "sanctuary", "slug": "gift-box"}) == {
        "kind": "page", "page": "sanctuary", "slug": "gift-box",
    }
    assert validated_reference({"kind": "page", "page": "sanctuary", "slug": "../x"}) == {
        "kind": "page", "page": "sanctuary",
    }
    assert validated_reference({"kind": "page", "page": "atelier", "work_id": 42, "secret": "x"}) == {
        "kind": "page", "page": "atelier", "work_id": 42,
    }
    for page in ("mercari", "economy", "screen", "projects", "fleet"):
        assert validated_reference({"kind": "page", "page": page, "secret": 1}) == {"kind": "page", "page": page}


def test_creation_link_survives_bridge_history_and_failed_call_has_no_link():
    call={"tool":"hakoniwa_nijika_sanctuary","args":{"op":"update","slug":"calc"},"ok":True}
    transcript=_build_bridge_transcript("hello","done",[call],[])
    assert extract_tool_log(transcript)[0]["ui"] == {"kind":"creation","id":"calc"}
    call["ok"]=False
    assert "ui" not in extract_tool_log(_build_bridge_transcript("hello","failed",[call],[]))[0]
    # Older clients may only have progress log references.
    assert extract_tool_log(_build_bridge_transcript("", "", [], [{"name":"hakoniwa_nijika_sanctuary", "ok":True,"ui":{"kind":"creation","id":"calc"}}]))[0]["ui"]["id"] == "calc"

import pytest
from types import SimpleNamespace
from hakoniwa import nijika_bridge, streams

@pytest.mark.asyncio(loop_scope="session")
async def test_completed_tool_publishes_refresh_and_keeps_only_safe_reference(pool, clean):
    brain=SimpleNamespace(live_runs={12:{"phase":"thinking","steps":0,"tool_log":[]}})
    await nijika_bridge.apply_progress(pool,brain,{"run_id":12,"tool_start":{"name":"hakoniwa_nijika_sanctuary","ui_args":{"op":"update","slug":"calc","code_html":"private"}}})
    assert not streams.recent_space_events()
    await nijika_bridge.apply_progress(pool,brain,{"run_id":12,"tool_done":{"ok":True}})
    assert brain.live_runs[12]["tool_log"][0]["ui"] == {"kind":"creation","id":"calc"}
    event=streams.recent_space_events()[-1]
    assert event["event"] == "resource_changed"
    assert "private" not in json.dumps(event)

@pytest.mark.asyncio(loop_scope="session")
async def test_late_progress_cannot_replace_completed_history(pool, clean):
    async with pool.acquire() as conn:
        rid=await conn.fetchval("INSERT INTO butler_runs(job,trigger,status) VALUES('ask','owner','done') RETURNING id")
    brain=SimpleNamespace(live_runs={})
    result=await nijika_bridge.apply_progress(pool,brain,{"run_id":rid,"tool_done":{"ok":True}})
    assert result["cancel_requested"] is True
    assert rid not in brain.live_runs
    assert not streams.recent_space_events()


def test_her_answer_names_a_place_and_gets_a_go_look_link():
    """问她「现在最该推进什么」：答里点到项目、煤炉，答案下面给这两处的「去看看」；她这一轮真去写过的页面（goto）不重复给；
    只认这些地方本身的叫法，最多三处，按先后；失败、没答出来的不给。"""
    from hakoniwa import agent_ui, plain_chat
    said = "现在最该推进两件：卡牌合作那个项目，周四前把样稿回给对方；还有煤炉，三件待发货今天寄掉。论文和日语先放着。"
    st, _, parts = plain_chat.nijika_final({"status": "done", "answer": said, "tool_log": []})
    assert st == "done"
    assert [(p["page"], p["label"]) for p in parts if p["type"] == "mention"] == [("projects", "项目"), ("mercari", "煤炉经营")]
    assert not [p for p in parts if p["type"] == "goto"]            # 不当成她写过的页面，壳不会自动跳过去

    # 她这一轮在日历上记了一笔（goto calendar），答话里又说到日历和邮件：日历不重复，邮件给一条
    run = {"status": "done", "answer": "日历上记好了，邮件那边我晚点看。",
           "tool_log": [{"ok": True, "ui": {"kind": "page", "page": "calendar", "date": "2026-11-19"}}]}
    parts = plain_chat.nijika_final(run)[2]
    assert [p["page"] for p in parts if p["type"] == "goto"] == ["calendar"]
    assert [p["page"] for p in parts if p["type"] == "mention"] == ["mail"]

    assert len(agent_ui.page_mentions("日历、邮箱、煤炉、项目、画桌都看了")) == agent_ui.MENTION_MAX
    assert agent_ui.page_mentions("今天天气不错，出去走走吧") == []
    assert [p["type"] for p in plain_chat.nijika_final({"status": "failed", "answer": "煤炉那边", "error": "x", "tool_log": []})[2]] == ["text"]


def test_decide_mention_and_no_duplicate_when_open_inline_approval_exists():
    """命中「等你定」返回 decide 指针；消息已有未结内联拍板卡（open approval 或 ask item）时不重复加 decide，其它页面照常。"""
    from hakoniwa import agent_ui, plain_chat

    text = "卡片在『等你定』里，点一下我就把这条待办结掉；主邮箱也有新信。"
    assert agent_ui.page_mentions(text) == [
        {"type": "mention", "page": "decide", "label": "等你定"},
        {"type": "mention", "page": "mail", "label": "邮箱"},
    ]
    assert agent_ui.page_mentions(text, has_open_approval=True) == [
        {"type": "mention", "page": "mail", "label": "邮箱"},
    ]
    assert agent_ui.has_open_inline_approval([{"type": "items", "items": [{"id": 1, "state": "ask"}]}]) is True
    assert agent_ui.has_open_inline_approval([{"type": "items", "items": [{"id": 1, "state": "done"}]}]) is False
    assert agent_ui.has_open_inline_approval([{"type": "approval", "item_id": 1, "state": "open"}]) is True
    assert agent_ui.has_open_inline_approval([{"type": "approval", "item_id": 1, "state": "accepted"}]) is False

    # nijika_final：有未结建议卡时不重复挂 decide，只留邮箱
    run_with_ask = {
        "status": "done",
        "answer": text,
        "tool_log": [],
        "items": [{"id": 525, "mode": "suggested", "status": "open", "title": "结掉待办", "action": {"type": "note"}}],
    }
    parts_with_ask = plain_chat.nijika_final(run_with_ask)[2]
    assert [p["page"] for p in parts_with_ask if p["type"] == "mention"] == ["mail"]
    assert any(p["type"] == "items" and p["items"][0]["id"] == 525 for p in parts_with_ask)

    # nijika_final：无未结建议卡时保留 decide 与 mail
    parts_plain = plain_chat.nijika_final({"status": "done", "answer": text, "tool_log": []})[2]
    assert [p["page"] for p in parts_plain if p["type"] == "mention"] == ["decide", "mail"]
