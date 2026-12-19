"""Owner answers apply to the question version seen, including the brought fallback."""
from unittest.mock import AsyncMock

import pytest

from hakoniwa import apns, butler_http, confirm_cards, http_core, nijika_bridge as bridge, plain_chat
from test_oauth import _owner_session
from test_plain_chat import Gateway, chat_clean, running, until_db


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("route", ["regular", "brought", "brought_fallback"])
@pytest.mark.parametrize("case", ["stale", "fresh", "legacy", "blank"])
async def test_card_answer_checks_the_displayed_question(pool, chat_clean, settings, monkeypatch, route, case):
    for name in ("enqueue_decide_sync", "notify_decision_card", "notify_nijika_complete"):
        monkeypatch.setattr(apns, name, AsyncMock())
    monkeypatch.setattr(bridge, "_push_told", AsyncMock())
    monkeypatch.setattr(plain_chat, "NIJIKA_POLL", 0.01)
    monkeypatch.setattr(butler_http, "NIJIKA_WAKE_WAIT_SECONDS", 0)
    monkeypatch.setattr(confirm_cards.plain, "reword", AsyncMock(return_value={
        "title": "海报用哪一版？", "why": "请选择要比较的海报。"}))
    gw = Gateway()
    async with running(settings, monkeypatch, gw, owner=False) as client:
        st = http_core.state
        client.cookies.set("hk_session", await _owner_session(pool, settings))
        client.headers["Origin"] = st.settings.origin
        monkeypatch.setattr(st.brain, "_kick_chat_title", lambda *args: None)
        fallback = route == "brought_fallback"
        if not fallback:
            await bridge.poll_and_claim(pool, st.sealer, host="synthetic", lane="chat", wait_sec=0)
        async with pool.acquire() as c:
            item = await confirm_cards.create(
                c, st.sealer, run_id=None, key="ask:cover" if route == "regular" else "brought:2026-11-20",
                mode="suggested", kind="叩问", title="封面用哪一版？", why="请选择要比较的封面。",
                action={"type": "inquire", "options": ["白天", "夜景"]}, status="open")
        url = f"/api/butler/items/{item}"
        seen = (await client.get(url)).json()["item"]
        edited = (await client.post(url + "/unclear", json={})).json()["item"]
        assert seen["revision"] != edited["revision"] and edited["title"] == "海报用哪一版？"
        body = {"answer": "夜景"}
        if case != "legacy":
            body["expected_revision"] = {"stale": seen["revision"], "fresh": edited["revision"], "blank": ""}[case]
        result = await client.post(url + "/reply", json=body)
        current = (await client.get(url)).json()["item"]
        events = await pool.fetchval("SELECT count(*) FROM events WHERE source='hakoniwa-reply'")
        runs = await pool.fetchval("SELECT count(*) FROM butler_runs")
        pending = await pool.fetchval("SELECT count(*) FROM nijika_inbox WHERE task_kind='user_chat'")
        if result.status_code == 200 and not fallback:
            task = (await bridge.poll_and_claim(pool, st.sealer, host="synthetic", lane="chat", wait_sec=0))["task"]
            assert edited["title"] in task["prompt"]
            await bridge.complete_task(pool, st.sealer, st.brain, {
                "run_id": task["run_id"], "task_id": task["task_id"], "status": "done", "reply": "收到。"})
            await until_db(pool, "SELECT EXISTS(SELECT FROM chat_messages WHERE run_id=$1 AND status='done')", task["run_id"])
        assert not gw.calls and not gw.title_calls
        if case in {"stale", "blank"}:
            assert (result.status_code, current["status"], runs, events, pending) == (409, "open", 0, 0, 0)
            assert current["revision"] == edited["revision"] and "answer" not in current["action"]
        else:
            assert (result.status_code, current["status"], runs) == (200, "accepted", 1)
            assert current["action"]["answer"] == "夜景"
            assert (events, pending) == ((1, 0) if fallback else (0, 1))
