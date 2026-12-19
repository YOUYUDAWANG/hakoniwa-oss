"""A foreground failure must not offer another send as if its background work vanished."""
import json
from unittest.mock import AsyncMock

import pytest

from hakoniwa import apns, bg_control_tool, chat_main, http_core, nijika_bridge as bridge, plain_chat
from test_bg_control import HER, _dispatch
from test_oauth import _owner_session
from test_plain_chat import Gateway, chat_clean, done_message, parse, running, say, until_db  # noqa: F401


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("case", ["query", "queued", "running", "empty", "withdrawn", "lookup_only"])
async def test_failed_reply_after_owner_request(pool, settings, monkeypatch, chat_clean, case, tmp_path):
    monkeypatch.setattr(bridge, "_push_told", AsyncMock())
    monkeypatch.setattr(apns, "enqueue_decide_sync", AsyncMock())
    gateway = Gateway()
    async with running(settings, monkeypatch, gateway, owner=False) as client:
        st = http_core.state
        monkeypatch.setattr(st.brain, "_kick_chat_title", lambda *a: None)
        client.cookies.set("hk_session", await _owner_session(pool, settings))
        client.headers["Origin"] = st.settings.origin
        await bridge.poll_and_claim(pool, st.sealer, host="synthetic", lane="chat", wait_sec=0)
        async with pool.acquire() as conn:
            tid = await chat_main.ensure_main_thread(conn, st.sealer)
        original = "先查原稿，能办就只做一张纸月封面"
        stream = say(client, tid, original)
        await until_db(pool, "SELECT EXISTS(SELECT 1 FROM nijika_inbox WHERE task_kind='user_chat' AND bridge_status='pending')")
        turn = (await bridge.poll_and_claim(pool, st.sealer, host="synthetic", lane="chat", wait_sec=0))["task"]
        assert turn["prompt"][:turn["user_text_length"]] == original
        qid, run, mid = turn["task_id"], turn["run_id"], turn["context"]["origin_message_id"]
        monkeypatch.setattr(bridge, "current_mcp_turn_meta", lambda: {"run_id": run, "task_id": qid, "lane": "chat"})
        lookup = await bg_control_tool.control_op(st, HER, op="status", task_id=0)
        assert lookup["match"] == "not_found"
        if case not in ("query", "lookup_only"):
            bg = await _dispatch(st, monkeypatch, run, qid, "一张纸月封面")
            if case == "running":
                assert (await bridge.poll_and_claim(pool, st.sealer, host="synthetic", lane="subconscious", wait_sec=0))["task"]["task_id"] == bg
            if case == "withdrawn":
                await pool.execute("UPDATE nijika_inbox SET payload=jsonb_set(payload,'{context,no_observe}','true') WHERE id=$1", bg)
        success = case in ("empty", "lookup_only")
        await bridge.complete_task(pool, st.sealer, None, {
            "task_id": qid, "run_id": run, "status": "done" if success else "error",
            "error": "" if success else "合成连接超时", "reply": "只核对了记录。" if case == "lookup_only" else "",
            "tool_calls": [{"tool": "mcp__alife__hakoniwa_subconscious", "args": {"op": "status"}, "ok": True}]})
        raw = (await stream).text
        msg = done_message(parse(raw))
        assert msg["status"] == ("done" if case == "lookup_only" else "failed")
        assert msg["parts"][0]["label"] == "调用后台工具"
        assert msg["parts"][0]["steps"] == [{"label": "调用后台工具", "ok": True}]
        tip = (await client.get(f"/api/chat/threads/{tid}/messages/{mid}/progress")).json()
        url = f"/api/chat/messages/{msg['id']}/events"
        history = (await client.get(f"/api/chat/threads/{tid}?limit=20")).json()
        (tmp_path / f"{case}.json").write_text(json.dumps(dict(raw=raw, history=history, tip=tip)))
        assert "card_followup" not in plain_chat._live_job(msg["id"]).terminal[1]
        assert done_message(parse((await client.get(url)).text)) == msg
        assert history["messages"][-1].get("card_followup") == msg.get("card_followup")
        assert history["messages"][0]["parts"][0]["text"] == original
        assert not gateway.calls
        if case not in ("query", "withdrawn", "lookup_only"):
            assert "再说一遍" not in msg["error"] and "再问一遍" not in msg["error"]
            assert msg["card_followup"] == tip["line"]
            # Re-check authorization on each replay; never cache live evidence.
            await pool.execute("UPDATE nijika_inbox SET payload=jsonb_set(payload,'{context,no_observe}','true') WHERE id=$1", qid)
            assert "card_followup" not in done_message(parse((await client.get(url)).text))
            assert "card_followup" not in (await client.get(f"/api/chat/threads/{tid}?limit=20")).json()["messages"][-1]
            assert await pool.fetchval("SELECT count(*) FROM nijika_inbox WHERE job='subconscious'") == 1
        else:
            assert not msg.get("card_followup")


def test_status_tool_label_is_not_a_dispatch_receipt():
    label = bridge.resolve_tool_label("mcp__alife__hakoniwa_subconscious")
    active = {"label": label + " · 合成摘要"}
    run = {"live": {"phase": "tool", "active_tool": active}, "tool_log": [active]}
    assert plain_chat.nijika_status(run) == "正在调用后台工具…（刚调用后台工具，已经查了 1 步）"
    assert plain_chat.nijika_final({"status": "done", "answer": "交后台查办"})[2] == [{"type": "text", "text": "交后台查办"}]


def test_saved_tool_label_is_not_a_dispatch_receipt():
    old = bridge.resolve_tool_label("mcp__alife__hakoniwa_subconscious")
    steps = [{"label": "查记录", "ok": True}, {"label": old, "ok": True},
             {"label": old, "ok": True}, {"label": old, "ok": False}]
    summary = plain_chat.tool_summary(steps)
    mixed = dict(summary, label="工坊启动失败", workshop_receipt="工坊启动失败")
    original = [summary, mixed, {"type": "text", "text": old}, {"type": "goto", "label": old},
                {"type": "tool", "label": "不要交后台查办 · 交后台查办前"}]
    before = json.dumps(original)
    result = plain_chat._normalize_assistant_parts(original)
    assert json.dumps(original) == before
    assert result[0]["label"] == "查记录 · 调用后台工具 2 次 · 1 步没办成"
    assert result[0]["steps"] == [steps[0], *[dict(s, label="调用后台工具") for s in steps[1:]]]
    assert result[1] == dict(mixed, steps=result[0]["steps"])
    assert result[2:] == original[2:]
    assert plain_chat._normalize_assistant_parts(result) == result
