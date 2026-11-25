"""她的跟进和她先开口（计划 docs/plans/one-agent-20261115.md 阶段 1.1、1.3）。

设计说明（）：「它得有足够的智能 不能什么事情都是我提醒它之后 它才去主动去做」。
以前她说「我明天再看一眼」没有任何机制保证到点会看：心事表有 next_look 这一列，只有已经关掉的心跳在用，
她的心事工具也设不了它。现在：她设回看时间 → 到点定时循环把那件事交给她跑一轮后台 → 她的回复写回当初那段对话、标未读、推手机。
"""

from __future__ import annotations

from datetime import datetime, time, timedelta
from types import SimpleNamespace

import pytest

from hakoniwa import nijika_bridge, nijika_mcp, plain_chat
from hakoniwa.auth import Principal
from hakoniwa.brain import schedule

from test_butler import FakeLLM, TODAY, TZ, make_brain

HER = Principal("key", "agent_host_15-nijika", frozenset({"nijika"}))
NOW = datetime.combine(TODAY, time(10, 0), TZ)


def test_next_look_accepts_relative_and_tokyo_times_and_refuses_the_past():
    assert nijika_mcp.parse_next_look("", NOW) is None
    assert nijika_mcp.parse_next_look("none", NOW) is False
    assert nijika_mcp.parse_next_look("30m", NOW) == NOW + timedelta(minutes=30)
    assert nijika_mcp.parse_next_look("6h", NOW) == NOW + timedelta(hours=6)
    assert nijika_mcp.parse_next_look("1d", NOW) == NOW + timedelta(days=1)
    assert nijika_mcp.parse_next_look("2小时", NOW) == NOW + timedelta(hours=2)
    at = nijika_mcp.parse_next_look(f"{TODAY + timedelta(days=1)}T09:00", NOW)
    assert at == datetime.combine(TODAY + timedelta(days=1), time(9, 0), TZ)   # 没写时区按东京时间
    for bad in ("10s", "明天", f"{TODAY}T09:00", "90d"):
        with pytest.raises(ValueError):
            nijika_mcp.parse_next_look(bad, NOW)


async def _her_world(pool, settings):
    brain, _ = await make_brain(pool, settings, FakeLLM(["ok"]), clock=time(10, 0))
    st = SimpleNamespace(pool=pool, sealer=brain.sealer, brain=brain, settings=brain.settings)
    async with pool.acquire() as c:
        await nijika_bridge.ensure_state_row(c)
        await c.execute("UPDATE nijika_bridge_state SET host='agent_host_15-nijika', last_seen_at=now() WHERE id=1")
    return brain, st


async def _chat_turn(pool, sealer, text: str) -> tuple[int, int]:
    """一段对话里他说了一句、她这一轮正在答（桥上 busy 指着这一轮）。返回 (对话, 这一轮)。"""
    async with pool.acquire() as c:
        tid = await c.fetchval("INSERT INTO chat_threads(title) VALUES ('') RETURNING id")
        run = await c.fetchval("INSERT INTO butler_runs(job, trigger, status, input) VALUES ('ask', 'owner', 'running', $1) RETURNING id", sealer.seal(text))
        user = await c.fetchval("INSERT INTO chat_messages(thread_id, role, speaker, parts) VALUES ($1, 'user', 'user', $2) RETURNING id",
                                tid, plain_chat._seal_parts(sealer, [{"type": "text", "text": text}]))
        await c.execute("INSERT INTO chat_messages(thread_id, parent_id, role, speaker, status, run_id) VALUES ($1, $2, 'assistant', 'nijika', 'done', $3)",
                        tid, user, run)
        await c.execute("UPDATE nijika_bridge_state SET busy_run_id=$1, last_seen_at=now() WHERE id=1", run)
    return tid, run


@pytest.mark.asyncio(loop_scope="session")
async def test_she_sets_a_follow_up_in_chat_and_it_remembers_which_conversation(pool, clean, settings):
    brain, st = await _her_world(pool, settings)
    tid, _ = await _chat_turn(pool, brain.sealer, "明天早上帮我再看一眼 Switch 2 的价格")
    out = await nijika_mcp.nijika_concern_op(st, HER, op="upsert", origin="user", title="Switch 2 的价格有没有降", next_look="1d")
    assert out["ok"] and "follow_up" in out
    async with pool.acquire() as c:
        row = await c.fetchrow("SELECT next_look, tell_thread FROM concerns WHERE id=$1", out["concern"]["id"])
    assert row["tell_thread"] == tid
    assert row["next_look"] == NOW + timedelta(days=1)

    # 写错了时间：照实报错，不悄悄改成别的时间
    bad = await nijika_mcp.nijika_concern_op(st, HER, op="upsert", concern_id=out["concern"]["id"], next_look="明天")
    assert bad["ok"] is False and "next_look" in bad["error"]
    # 结掉就清掉回看时间
    await nijika_mcp.nijika_concern_op(st, HER, op="resolve", concern_id=out["concern"]["id"])
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT next_look FROM concerns WHERE id=$1", out["concern"]["id"]) is None


@pytest.mark.asyncio(loop_scope="session")
async def test_due_follow_up_wakes_her_once_and_her_reply_lands_in_that_conversation(pool, clean, settings):
    brain, st = await _her_world(pool, settings)
    tid, run = await _chat_turn(pool, brain.sealer, "过五分钟帮我看一眼价格")
    made = await nijika_mcp.nijika_concern_op(st, HER, op="upsert", origin="user", title="看一眼 Switch 2 的价格", next_look="5m")
    cid = made["concern"]["id"]
    async with pool.acquire() as c:   # 她答完了这一句
        await c.execute("UPDATE butler_runs SET status='done' WHERE id=$1", run)
        await c.execute("UPDATE nijika_bridge_state SET busy_run_id=NULL WHERE id=1")

    assert await schedule.follow_ups(brain, NOW + timedelta(minutes=4)) == []   # 还没到点
    woke = await schedule.follow_ups(brain, NOW + timedelta(minutes=6))
    assert [c for c, _ in woke] == [cid]
    assert await schedule.follow_ups(brain, NOW + timedelta(minutes=7)) == []   # 只叫一次：叫之前把回看时间清掉了
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT next_look FROM concerns WHERE id=$1", cid) is None

    task = (await nijika_bridge.poll_and_claim(pool, brain.sealer, host="agent_host_15-nijika", wait_sec=0, lane="bg"))["task"]
    assert task["job"] == "follow_up" and task["context"]["concern_id"] == cid
    assert "到点回来看" in task["prompt"] and "看一眼 Switch 2 的价格" in task["prompt"] and plain_chat.SILENT_REPLY in task["prompt"]
    await nijika_bridge.complete_task(pool, brain.sealer, brain, {"task_id": task["task_id"], "status": "done",
                                                                  "reply": "价格没变，还是 49980 日元。我明天再看一次。"})
    async with pool.acquire() as c:
        msgs = await c.fetch("SELECT role, speaker, parent_id, parts FROM chat_messages WHERE thread_id=$1 ORDER BY id", tid)
        unread = await c.fetchval("SELECT unread_at FROM chat_threads WHERE id=$1", tid)
        assert await plain_chat.unread_count(c) == 1
    last = msgs[-1]
    assert (last["role"], last["speaker"]) == ("assistant", "nijika")
    assert plain_chat._parts(brain.sealer, last["parts"])[0]["text"].startswith("价格没变")
    assert unread is not None


@pytest.mark.asyncio(loop_scope="session")
async def test_follow_up_waits_while_she_is_offline(pool, clean, settings):
    """家里离线：到点了也先放着（计划 2.4：定时顺延到她回来），回来以后下一拍再叫。"""
    brain, st = await _her_world(pool, settings)
    made = await nijika_mcp.nijika_concern_op(st, HER, op="upsert", origin="user", title="看一眼快递到哪了", next_look="5m")
    async with pool.acquire() as c:
        await c.execute("UPDATE nijika_bridge_state SET last_seen_at=now() - interval '10 minutes' WHERE id=1")
    assert await schedule.follow_ups(brain, NOW + timedelta(minutes=10)) == []
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT next_look FROM concerns WHERE id=$1", made["concern"]["id"]) is not None
        await c.execute("UPDATE nijika_bridge_state SET last_seen_at=now() WHERE id=1")
    assert [c for c, _ in await schedule.follow_ups(brain, NOW + timedelta(minutes=11))] == [made["concern"]["id"]]


@pytest.mark.asyncio(loop_scope="session")
async def test_watched_refund_requires_matching_statement_and_does_not_reopen_on_retry(pool, clean, settings):
    brain, st = await _her_world(pool, settings)
    owner = Principal("owner", "test")
    tid, _ = await _chat_turn(pool, brain.sealer, "帮我盯退款，明天没到叫我")
    watch = dict(op="watch", watch_kind="refund", watch_anchor="ledger:R-112",
                 title="退货退款", waiting_for="R-112 退回 4500 日元", next_look="1d")
    assert not (await nijika_mcp.nijika_concern_op(st, HER, **(watch | {"next_look": "none"})))["ok"]
    made = await nijika_mcp.nijika_concern_op(st, owner, **watch)
    cid = made["concern"]["id"]
    assert made["concern"]["status"] == "waiting"
    assert made["concern"]["watch_anchor"] == "ledger:R-112"
    assert made["concern"]["next_look"]
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT tell_thread FROM concerns WHERE id=$1", cid) == tid
        row = await c.fetchval("""INSERT INTO transactions(direction,amount,created_by,source,ext_id,on_date)
            VALUES ('收入',4500,'test','csv','OTHER',(now() AT TIME ZONE 'Asia/Tokyo')::date) RETURNING id""")
    close = dict(op="resolve", concern_id=cid, evidence=f"transaction:{row}", note="流水号和退款金额均相符")
    assert not (await nijika_mcp.nijika_concern_op(st, owner, **close))["ok"]
    assert not (await nijika_mcp.nijika_concern_op(st, owner, **(close | {"evidence": ""})))["ok"]
    async with pool.acquire() as c:
        await c.execute("UPDATE transactions SET ext_id='R-112', source='mail' WHERE id=$1", row)
    assert not (await nijika_mcp.nijika_concern_op(st, owner, **close))["ok"]
    async with pool.acquire() as c:
        await c.execute("UPDATE transactions SET source='csv' WHERE id=$1", row)
    matched = await nijika_mcp.nijika_concern_op(st, owner, op="check", concern_id=cid)
    assert [r["evidence"] for r in matched["candidates"]] == [close["evidence"]]
    done = await nijika_mcp.nijika_concern_op(st, owner, **close)
    assert done["concern"]["status"] == "closed" and not done["concern"]["next_look"]
    assert close["evidence"] in done["concern"]["log"][-1]["text"]
    retry = await nijika_mcp.nijika_concern_op(st, owner, **watch)
    assert (retry["concern"]["id"], retry["concern"]["status"]) == (cid, "closed")
    assert await schedule.follow_ups(brain, NOW + timedelta(days=2)) == []


@pytest.mark.asyncio(loop_scope="session")
async def test_watched_reply_only_finds_new_mail_in_original_conversation(pool, clean, settings):
    brain, st = await _her_world(pool, settings)
    owner = Principal("owner", "test")
    async with pool.acquire() as c:
        await c.execute("INSERT INTO mail_accounts(email,refresh_token,scope,connected_by) VALUES('a@test','','','test')")
        await c.execute("""INSERT INTO mail_messages(id,account,received_at,thread_id)
            VALUES ('orig','a@test',now()-interval '1 day','thread1')""")
    watch = dict(op="watch", title="等报价", watch_kind="reply", watch_anchor="mail:orig",
                 waiting_for="对方报最终含税价", next_look="5m")
    made = await nijika_mcp.nijika_concern_op(st, owner, **watch)
    cid = made["concern"]["id"]
    async with pool.acquire() as c:
        await c.execute("""INSERT INTO mail_messages(id,account,received_at,thread_id) VALUES
            ('old','a@test',now()-interval '1 hour','thread1'),('reply','a@test',now(),'thread1'),
            ('different','a@test',now(),'thread2')""")
    with pytest.raises(PermissionError):
        await nijika_mcp.nijika_concern_op(st, HER, op="check", concern_id=cid)
    checked = await nijika_mcp.nijika_concern_op(st, owner, op="check", concern_id=cid)
    assert [r["evidence"] for r in checked["candidates"]] == ["mail:reply"]
    assert checked["concern"]["status"] == "waiting"  # a reply might only acknowledge receipt
    await nijika_mcp.nijika_concern_op(st, owner, op="pause", concern_id=cid)
    assert await schedule.follow_ups(brain, NOW + timedelta(minutes=6)) == []
    resumed = await nijika_mcp.nijika_concern_op(st, owner, op="resume", concern_id=cid)
    assert resumed["concern"]["next_look"] == made["concern"]["next_look"]
    assert [i for i, _ in await schedule.follow_ups(brain, NOW + timedelta(minutes=6))] == [cid]
    task = (await nijika_bridge.poll_and_claim(pool, brain.sealer, host="agent_host_15-nijika", wait_sec=0, lane="bg"))["task"]
    assert "对方报最终含税价" in task["prompt"] and "mail:orig" in task["prompt"] and "op='check'" in task["prompt"]


@pytest.mark.asyncio(loop_scope="session")
async def test_delivery_confirmation_must_be_from_owner_here_after_delegation(pool, clean, settings):
    brain, st = await _her_world(pool, settings)
    tid, _ = await _chat_turn(pool, brain.sealer, "帮我盯样品")
    made = await nijika_mcp.nijika_concern_op(st, HER, op="watch", title="样品", watch_kind="delivery",
                                              waiting_for="我确认收到", next_look="1d")
    async with pool.acquire() as c:
        mid = await c.fetchval("""INSERT INTO chat_messages(thread_id,role,speaker,parts)
            VALUES($1,'user','user',$2) RETURNING id""", tid, plain_chat._seal_parts(
                brain.sealer, [{"type": "text", "text": "还没收到"}]))
    args = dict(op="resolve", concern_id=made["concern"]["id"], evidence=f"message:{mid}", note="收到")
    assert not (await nijika_mcp.nijika_concern_op(st, HER, **args))["ok"]
    async with pool.acquire() as c:
        confirmed = await c.fetchval("""INSERT INTO chat_messages(thread_id,role,speaker,parts)
            VALUES($1,'user','user',$2) RETURNING id""", tid, plain_chat._seal_parts(
                brain.sealer, [{"type": "text", "text": "样品已经收到了"}]))
    done = await nijika_mcp.nijika_concern_op(st, HER, **(args | {"evidence": f"message:{confirmed}", "note": "样品已经收到了"}))
    assert done["concern"]["status"] == "closed"


@pytest.mark.asyncio(loop_scope="session")
async def test_quiet_reply_writes_nothing_and_busy_conversation_goes_to_her_thread(pool, clean, settings):
    brain, _ = await _her_world(pool, settings)
    async with pool.acquire() as c:
        assert await plain_chat.post_from_her(c, brain.sealer, text="（不打扰）。") is None
        assert await c.fetchval("SELECT count(*) FROM chat_messages") == 0
        # 那段对话他正和她说着（最后一条还在出字）：不插进去，写进「助手找你」
        tid = await c.fetchval("INSERT INTO chat_threads(title) VALUES ('') RETURNING id")
        await c.execute("INSERT INTO chat_messages(thread_id, role, speaker, status) VALUES ($1, 'assistant', 'nijika', 'streaming')", tid)
        told = await plain_chat.post_from_her(c, brain.sealer, text="快递今天下午到。别的没变。", thread_id=tid)
        assert told["thread_id"] != tid and told["first"] == "快递今天下午到。"
        title = await c.fetchval("SELECT title FROM chat_threads WHERE id=$1", told["thread_id"])
        assert brain.sealer.open(title) == plain_chat.HER_THREAD_TITLE
        # 下一次还是同一段
        again = await plain_chat.post_from_her(c, brain.sealer, text="顺便：明天有雨。")
        assert again["thread_id"] == told["thread_id"]


@pytest.mark.asyncio(loop_scope="session")
async def test_long_turn_that_finishes_while_he_is_away_is_marked_unread(pool, clean, settings):
    """计划阶段 1.4：一轮超过 30 秒、做完时他已经不在看这段对话（没有页面接着事件流），标未读（并推手机）。
    还开着这一页、或者答得快的不标。"""
    import asyncio

    brain, _ = await _her_world(pool, settings)
    async with pool.acquire() as c:
        tid = await c.fetchval("INSERT INTO chat_threads(title) VALUES ('') RETURNING id")

    def job(age: float, watching: bool) -> plain_chat.Job:
        j = plain_chat.Job(message_id=1, thread_id=tid, user_id=1, model="", actor="owner", pool=pool, sealer=brain.sealer)
        j.started = j.loop.time() - age
        j.text = "表做好了：新干线最快，夜巴最便宜。"
        if watching:
            j.subscribers.add(asyncio.Queue())
        return j

    async def unread() -> bool:
        async with pool.acquire() as c:
            return await c.fetchval("SELECT unread_at IS NOT NULL FROM chat_threads WHERE id=$1", tid)

    await plain_chat._call_back_if_away(job(10, watching=False))
    assert not await unread()          # 答得快：不打扰
    await plain_chat._call_back_if_away(job(45, watching=True))
    assert not await unread()          # 他还开着这一页
    await plain_chat._call_back_if_away(job(45, watching=False))
    assert await unread()
