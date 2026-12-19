"""ref: 页面选中项只能收窄原对话已有的只读查找，不是派活或授权的依据。"""
import json
from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from hakoniwa import bg_control_tool, dispatch_recall, nijika_bridge as bridge, plain_chat
from hakoniwa.chat_bridge_runtime import ChatBridgeRuntime
from hakoniwa.seal import Sealer
from test_bg_control import HER
from test_butler import OWNER
from test_dispatch_recall import _item, _turn

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def _ask(c, st, tid, target, monkeypatch, *, queued=None, focus=None):
    prompt = "上次那件事后来呢"

    async def context(obj):
        return await plain_chat._extra({
            "scope": {"area": "desk", "object": f"item:{obj}"},
            "focus": {"app_id": "desk", "title": "同名研究"},
            "reply_form": "bubble",
        }, OWNER)

    mid = await c.fetchval(
        """INSERT INTO chat_messages(thread_id,parent_id,role,speaker,parts,status)
           VALUES ($1,(SELECT max(id) FROM chat_messages WHERE thread_id=$1),'user','user',$2,'done') RETURNING id""",
        tid, plain_chat._seal_parts(st.sealer, [{"type": "text", "text": prompt}]))
    ctx = {**await context(target), "chat_thread_id": tid, "origin_message_id": mid}
    if focus:
        ctx["focus_context"].update(kind="butler_item", id=f"item:{focus}")
    st.brain = ChatBridgeRuntime(st.pool, st.sealer, None, None, st.settings, date.today, datetime.now)
    await bridge.ensure_state_row(c)
    await c.execute("UPDATE nijika_bridge_state SET last_seen_at=now() WHERE id=1")
    rid, _, task = await st.brain._begin_full("ask", "owner", prompt, None, "fast", ctx)
    saved = await c.fetchval("SELECT request_context FROM butler_runs WHERE id=$1", rid)
    assert json.loads(st.sealer.open(saved))["chat_scope"] == ctx["chat_scope"]
    if queued:
        ctx.update(await context(queued))
        await c.execute("""UPDATE nijika_inbox SET payload=jsonb_set(payload,'{context,chat_scope}',$2::jsonb)
                           WHERE id=$1""", task, ctx["chat_scope"])
    claimed = (await bridge.poll_and_claim(st.pool, st.sealer, host="isolated", wait_sec=0, lane="chat"))["task"]
    assert claimed["task_id"] == task and claimed["context"]["chat_scope"] == ctx["chat_scope"]
    monkeypatch.setattr(bridge, "current_mcp_turn_meta", lambda: {"run_id": rid, "task_id": task, "lane": "chat"})
    return rid, task


async def _state(c):
    return await c.fetch("""
        SELECT id,status,exec,action,(SELECT count(*) FROM nijika_inbox) AS tasks,
               (SELECT count(*) FROM chat_messages) AS messages,
               (SELECT count(*) FROM her_reach_log) AS notifications
        FROM butler_items ORDER BY id""")


@pytest.mark.parametrize("case", [
    "other_thread", "unbound", "withdrawn", "key", "branch", "unknown", "oversized", "disagree",
    "ask_cancelled", "ask_private", "wake_private", "focus_conflict", "claim_lost",
])
async def test_selected_item_must_belong_to_live_owner_path(pool, clean, settings, monkeypatch, case):
    st = SimpleNamespace(pool=pool, sealer=Sealer(settings.seal_key.get_secret_value()), settings=settings)
    monkeypatch.setattr(bridge, "_push_told", AsyncMock())
    monkeypatch.setattr(bridge.apns, "enqueue_for_active_endpoints", AsyncMock())
    async with pool.acquire() as c:
        tid, other = [await c.fetchval("INSERT INTO chat_threads DEFAULT VALUES RETURNING id") for _ in range(2)]
        _, local = await _turn(c, st.sealer, tid, "不相干的旧委托")
        distractor = await _item(c, st.sealer, local, "old")
        mid, origin = await _turn(c, st.sealer, other if case == "other_thread" else tid, "原委托专属词",
                                  trigger="key:external" if case == "key" else "owner")
        selected = await _item(c, st.sealer, None if case == "unbound" else origin, "selected")
        if case == "unbound":
            # 回答或审批时带出的关联不代表原委托出自此轮。
            await c.execute("INSERT INTO butler_chat_items(run_id,item_id) VALUES($1,$2)", local, selected)
        if case == "branch":
            # 旧草稿所指回合在同对话另一分支，不在此句上溯链。
            fork, _ = await _turn(c, st.sealer, tid, "换一条分支")
            await c.execute("""UPDATE chat_messages SET parent_id=(SELECT id FROM chat_messages WHERE run_id=$1)
                               WHERE id=$2""", local, fork)
        target = {"unknown": 987654321, "oversized": "9" * 100}.get(case, selected)
        ask, task = await _ask(c, st, tid, target, monkeypatch,
                               queued=distractor if case == "disagree" else None,
                               focus=distractor if case == "focus_conflict" else None)
        if case == "withdrawn":
            await c.execute("UPDATE butler_runs SET request_context=$2 WHERE id=$1",
                            origin, st.sealer.seal('{"no_observe":true}'))
        elif case == "wake_private":
            # 防御旧行只保留 wake 信号；正常入队会双写。
            source = await bridge.enqueue_chat(c, st.sealer, prompt="原委托专属词", run_id=origin,
                                               context={"chat_thread_id": tid, "origin_message_id": mid, "no_observe": True})
            await c.execute("""UPDATE nijika_inbox SET payload=payload #- '{context,no_observe}',bridge_status='done'
                               WHERE id=$1""", source)
        elif case == "ask_cancelled":
            assert await st.brain.cancel(ask)
        elif case == "claim_lost":
            await c.execute("UPDATE nijika_inbox SET bridge_status='done' WHERE id=$1", task)
        elif case == "ask_private":
            await c.execute("""UPDATE nijika_inbox SET payload=jsonb_set(payload,'{context,no_observe}','true')
                               WHERE id=$1""", task)
        state = await _state(c)
        lookups = [{}, {"query": "同名研究"}]
        if case in {"other_thread", "withdrawn", "key", "wake_private"}:
            lookups.append({"source": "dispatch", "origin_message_id": mid})
        for args in lookups:
            result = await bg_control_tool.control_op(st, HER, op="status", task_id=0, **args)
            assert not result.get("ok") or result.get("match") == "not_found", result
            assert not {"receipt", "origin", "artifacts", "summary", "choices"}.intersection(result)
            assert "原委托专属词" not in str(result) and "不相干的旧委托" not in str(result)
        for op in ("stop", "amend"):
            with pytest.raises(ValueError, match="task_id"):
                await bg_control_tool.control_op(st, HER, op=op, task_id=0)
        assert await _state(c) == state
        bridge._push_told.assert_not_awaited()
        bridge.apns.enqueue_for_active_endpoints.assert_not_awaited()


@pytest.mark.parametrize("withdraw", ["request", "source"])
async def test_desk_status_rechecks_permission_before_return(pool, clean, settings, monkeypatch, withdraw):
    st = SimpleNamespace(pool=pool, sealer=Sealer(settings.seal_key.get_secret_value()), settings=settings)
    async with pool.acquire() as c:
        tid = await c.fetchval("INSERT INTO chat_threads DEFAULT VALUES RETURNING id")
        _, origin = await _turn(c, st.sealer, tid, "原委托专属词")
        iid = await _item(c, st.sealer, origin, "selected")
        ask, _ = await _ask(c, st, tid, iid, monkeypatch)

        async def status():
            return await bg_control_tool.control_op(st, HER, op="status", task_id=0)

        state = await _state(c)
        assert (await status())["item_id"] == iid
        assert await _state(c) == state
        read, changed = dispatch_recall.read_candidate, False

        async def revoke_after_read(*args, **kwargs):
            nonlocal changed
            out = await read(*args, **kwargs)
            if not changed:
                assert out["item_id"] == iid
                if withdraw == "request":
                    assert await st.brain.cancel(ask)
                else:
                    await c.execute("UPDATE butler_runs SET request_context=$2 WHERE id=$1",
                                    origin, st.sealer.seal('{"no_observe":true}'))
                changed = True
            return out

        monkeypatch.setattr(dispatch_recall, "read_candidate", revoke_after_read)
        result = await status()
        assert changed and (not result.get("ok") or result.get("match") == "not_found")
        assert "原委托专属词" not in str(result) and not result.get("receipt")
