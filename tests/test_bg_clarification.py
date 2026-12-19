"""Same-name owner commissions: distinguish recorded amendments, never executor claims."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from hakoniwa import bg_control_tool, bg_recall, nijika_bridge as bridge
from hakoniwa.seal import Sealer
from test_bg_control import HER, _claim, _ctl, _dispatch
from test_workshop_origin_recall import _owner


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("case", ["same_report", "same_change", "withdraw", "sensitive", "private_link", "outdated", "invalid"])
async def test_short_difference_from_the_same_thread(pool, clean, settings, monkeypatch, case):
    st = SimpleNamespace(pool=pool, sealer=Sealer(settings.seal_key.get_secret_value()), settings=settings)
    monkeypatch.setattr(bridge, "_push_told", AsyncMock())
    monkeypatch.setattr(bridge.apns, "notify_nijika_complete", AsyncMock())
    async with pool.acquire() as c:
        tid, outside = [await c.fetchval("INSERT INTO chat_threads DEFAULT VALUES RETURNING id") for _ in range(2)]

        async def issue(thread, note):
            mid, rid, front = await _owner(c, st, thread, "帮我核对纸船海报")
            task = await _dispatch(st, monkeypatch, rid, front, "核对纸船海报")
            assert (await _ctl(st, "amend", task, "取消旧配色"))["goal_rev"] == 2
            assert (await _ctl(st, "amend", task, note))["goal_rev"] == 3
            assert (await _claim(pool, st.sealer))["task_id"] == task
            await bridge.complete_task(pool, st.sealer, None, {"task_id": task, "status": "done", "reply": "全部办好了。"})
            return mid, rid, task

        a, run, first = await issue(tid, "只看夜景版")
        b, _, second = await issue(tid, "只看夜景版" if case == "same_change" else "只看清晨版")
        await issue(outside, "只看夜景版")
        await c.execute("UPDATE nijika_inbox SET created_at=date_trunc('minute',now()) WHERE id=ANY($1::bigint[])",
                        [first, second])
        _, current, front = await _owner(c, st, tid, "之前纸船那件事后来呢？")
        monkeypatch.setattr(bridge, "current_mcp_turn_meta",
                            lambda: {"run_id": current, "task_id": front, "lane": "chat"})

        async def lookup(term=""):
            return await bg_control_tool.control_op(st, HER, op="status", task_id=0, query=term)

        async def snapshot():
            return await c.fetch("SELECT id,bridge_status,payload,reply FROM nijika_inbox ORDER BY id")

        before = await snapshot()
        with monkeypatch.context() as m:
            m.setattr(bg_recall, "read_candidate", AsyncMock(side_effect=AssertionError("no unselected results")))
            amb = await lookup()
            assert amb["match"] == "ambiguous" and not amb["more"] and amb == await lookup("纸船")
            assert "全部办好了" not in str(amb) and "旧配色" not in str(amb)
            choices = {v["origin_message_id"]: v for v in amb["choices"]}
            assert set(choices) == {a, b} and choices[a]["when"] == choices[b]["when"]
            assert choices[a]["latest_amend"] == {"rev": 3, "note": "只看夜景版"}
            assert "不代表已采纳" in amb["guidance"]
        if case == "same_report":
            assert choices[b]["latest_amend"]["note"] == "只看清晨版"
            result = await lookup("夜景")
            assert result["match"] == "unique" and result["task_id"] == first
            assert result["origin"]["origin_message_id"] == a and result["receipt"]["latest_goal"] == "unverified"
            assert result["goal_rev"] == 3 and result["summary"] == "全部办好了。"
            assert before == await snapshot()
        elif case == "same_change":
            assert await lookup("夜景") == amb and before == await snapshot()
        elif case == "withdraw":
            await c.execute("UPDATE butler_runs SET request_context=$2 WHERE id=$1", run,
                            st.sealer.seal('{"wake":{"no_observe":true}}'))
            assert (await lookup("夜景"))["match"] == "not_found"
            assert (await lookup())["task_id"] == second
        else:
            if case == "sensitive":
                await c.execute("UPDATE butler_runs SET request_context=$2 WHERE id=$1", run,
                                st.sealer.seal('{"sensitive":true}'))
            elif case == "outdated":
                await c.execute("""UPDATE nijika_inbox SET payload=jsonb_set(payload,'{control,goal_rev}','4')
                                    WHERE id=$1""", first)
            elif case == "invalid":
                await c.execute("""UPDATE nijika_inbox SET payload=jsonb_set(payload,'{control,amends}',
                                    to_jsonb('invalid'::text)) WHERE id=$1""", first)
            else:
                await c.execute("""UPDATE nijika_inbox SET payload=jsonb_set(payload,'{control,amends,1,note}',
                                    to_jsonb('/api/chat/files/private'::text)) WHERE id=$1""", first)
            safe = await lookup()
            assert safe["match"] == "ambiguous" and "private" not in str(safe)
            assert "latest_amend" not in next(v for v in safe["choices"] if v["task_id"] == first)


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("case", ["overlap", "private", "repeated"])
async def test_one_word_means_different_revisions(pool, clean, settings, monkeypatch, case):
    st = SimpleNamespace(pool=pool, sealer=Sealer(settings.seal_key.get_secret_value()), settings=settings)
    async with pool.acquire() as c:
        tid = await c.fetchval("INSERT INTO chat_threads DEFAULT VALUES RETURNING id")

        async def issue(old, latest):
            mid, run, turn = await _owner(c, st, tid, "核对纸船海报")
            bid = await _dispatch(st, monkeypatch, run, turn, "核对纸船海报")
            for note in (old, latest):
                assert (await _ctl(st, "amend", bid, note))["ok"]
            return mid, bid

        a, first = await issue("午后" if case != "repeated" else "夜景", "夜景")
        b, second = await issue("夜景 /api/chat/files/private" if case == "private" else "夜景", "清晨")
        _, run, turn = await _owner(c, st, tid, "夜景")
        monkeypatch.setattr(bridge, "current_mcp_turn_meta",
                            lambda: {"run_id": run, "task_id": turn, "lane": "chat"})

        async def lookup(term="", mid=0, bid=0):
            return await bg_control_tool.control_op(st, HER, op="status", task_id=bid, query=term, origin_message_id=mid)

        with monkeypatch.context() as m:
            m.setattr(bg_recall, "read_candidate", AsyncMock(side_effect=AssertionError("ambiguous")))
            out = await lookup("夜景")
            assert out["match"] == "ambiguous" and not out["more"] and "private" not in str(out)
            choices = {v["origin_message_id"]: v for v in out["choices"]}
            if case == "private":
                assert "amend_term_in" not in str(out)
                return
            assert choices[a]["amend_term_in"] == (["earlier", "latest"] if case == "repeated" else ["latest"])
            assert choices[b]["amend_term_in"] == ["earlier"] and choices[b]["latest_amend"]["note"] == "清晨"
            assert "午后" not in str(out) and "不代表已采纳" in out["guidance"]
        if case == "overlap":
            assert (await lookup("午后"))["task_id"] == first
        assert (await lookup(mid=a, bid=second))["match"] == "not_found"
        for mid, bid, goal in ((a, first, "夜景"), (b, second, "清晨")):
            status = await lookup(mid=mid, bid=bid)
            assert status["state"] == "queued" and status["amends"][-1]["note"] == goal
        assert await c.fetchval("SELECT count(*) FROM nijika_inbox WHERE sender='subconscious'") == 2
