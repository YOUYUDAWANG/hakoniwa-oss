"""她的跟进和她先开口（计划 docs/plans/one-agent-20261115.md 阶段 1.1、1.3）。

设计约定（ref）：「它得有足够的智能 不能什么事情都是我提醒它之后 它才去主动去做」。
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
from test_plain_chat import chat_clean  # noqa: F401

HER = Principal("key", "wsl-nijika", frozenset({"nijika"}))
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
        await c.execute("UPDATE nijika_bridge_state SET host='wsl-nijika', last_seen_at=now() WHERE id=1")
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

    task = (await nijika_bridge.poll_and_claim(pool, brain.sealer, host="wsl-nijika", wait_sec=0, lane="bg"))["task"]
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
    task = (await nijika_bridge.poll_and_claim(pool, brain.sealer, host="wsl-nijika", wait_sec=0, lane="bg"))["task"]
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
        # 那段对话他正和她说着（最后一条还在出字）：不插进去，写进「虹夏找你」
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


@pytest.mark.asyncio(loop_scope="session")
async def test_concern_list_compact_query_and_get_full_log(pool, clean, settings):
    """挂念 list 默认紧凑摘要（不再倾倒全量历史 log），支持 query 筛选与 op='get' 查完整经过。"""
    _, st = await _her_world(pool, settings)
    long_why = "日本邮政两件送达未收到包裹核查背景：" + ("细节说明" * 120)
    first = await nijika_mcp.nijika_concern_op(
        st, HER, op="upsert", key="parcel:jp-post", title="日本邮政两件未收包裹工单", why=long_why, note="初次登记"
    )
    cid = first["concern"]["id"]
    for idx in range(1, 7):
        await nijika_mcp.nijika_concern_op(
            st, HER, op="upsert", concern_id=cid, note=f"第{idx}次跟进记录：" + ("x" * 300)
        )
    await nijika_mcp.nijika_concern_op(st, HER, op="upsert", key="other:piano", title="周末练琴安排", why="与包裹无关")

    compact = await nijika_mcp.nijika_concern_op(st, HER, op="list")
    assert compact["ok"] and compact["total"] == 2 and compact["shown"] == 2
    jp = next(c for c in compact["concerns"] if c["id"] == cid)
    assert "log" not in jp
    assert jp["log_count"] == 7
    assert jp["last_log"]["text"].startswith("第6次跟进记录") and len(jp["last_log"]["text"]) <= 160
    assert len(jp["why"]) <= 180

    filtered = await nijika_mcp.nijika_concern_op(st, HER, op="list", query="日本邮政")
    assert filtered["total"] == 1 and filtered["concerns"][0]["id"] == cid

    full = await nijika_mcp.nijika_concern_op(st, HER, op="get", concern_id=cid)
    assert full["ok"] and len(full["concern"]["log"]) == 7 and full["concern"]["why"] == long_why

@pytest.mark.asyncio(loop_scope="session")
async def test_renewal_discussion_reschedule_crosses_day_and_keeps_due_fact(pool, chat_clean, settings, monkeypatch, tmp_path):
    """Actual chat, concern tool, scheduler, two sessions. Only the model's tool choices and receipt text are scripted."""
    import asyncio
    import json
    import httpx
    from hakoniwa import clock, http_core, living_desk
    from test_oauth import _owner_session
    from test_plain_chat import Gateway, done_message, new_thread, read, running, say

    initial = NOW
    tomorrow = initial + timedelta(days=1)
    next_week = initial + timedelta(days=7)
    due_date = tomorrow.date()
    current = initial

    async def no_push(*args, **kwargs):
        return None

    monkeypatch.setattr(nijika_bridge, "_push_told", no_push)
    monkeypatch.setattr(plain_chat, "NIJIKA_POLL", .01)
    monkeypatch.setattr(clock, "now", lambda *args: current)
    monkeypatch.setattr(clock, "today", lambda *args: current.date())
    monkeypatch.setattr(living_desk, "_renewal_cache", {"day": None, "at": 0.0, "items": []})
    gw = Gateway()
    async with running(settings, monkeypatch, gw, owner=False) as web:
        st = http_core.state
        monkeypatch.setattr(st.brain, "now_fn", lambda: current)
        monkeypatch.setattr(st.brain, "today_fn", lambda: current.date())
        web.cookies.set("hk_session", await _owner_session(pool, settings))
        web.headers["Origin"] = st.settings.origin
        other_session = await _owner_session(pool, settings)
        opts = {"transport": web._transport, "base_url": "http://testserver",
                "cookies": {"hk_session": other_session}, "headers": {"User-Agent": "Hakoniwa/iOS synthetic-check", "Origin": st.settings.origin}}
        async with httpx.AsyncClient(**opts) as phone:
            assert web.cookies["hk_session"] != phone.cookies["hk_session"]
            tid = await new_thread(web)
            async with pool.acquire() as c:
                first_id, other_id = [r["id"] for r in await c.fetch(
                    """INSERT INTO manual_subscriptions(service,plan,amount,currency,period,next_renewal)
                       VALUES ('合成同品牌','代码',10,'JPY','month',$1),
                              ('合成同品牌','备份',20,'JPY','month',$1) RETURNING id""", due_date)]
            due_key = f"due:manual_subscription:{due_date}:{first_id}"
            other_key = f"due:manual_subscription:{due_date}:{other_id}"

            async def front(text, parent=None, client=web):
                request = say(client, tid, text, parent)
                for _ in range(240):
                    outcome = await nijika_bridge.poll_and_claim(pool, st.sealer, host="wsl-nijika", wait_sec=0, lane="chat", env=st.brain)
                    if outcome.get("task"):
                        return request, outcome["task"]
                    if request.done():
                        pytest.fail(f"未进入真实聊天队列：{(await request).status_code}")
                    await asyncio.sleep(.02)
                request.cancel()
                pytest.fail("聊天队列无领取")

            async def tool(task, **params):
                token = nijika_bridge.set_mcp_turn_meta({"run_id": task["run_id"], "task_id": task["task_id"], "lane": "chat"})
                try:
                    result = await nijika_mcp.nijika_concern_op(st, HER, **params)
                    assert result["ok"], result
                    return result
                finally:
                    nijika_bridge.reset_mcp_turn_meta(token)

            async def finish(req, task, reply):
                await nijika_bridge.complete_task(pool, st.sealer, st.brain,
                    {"task_id": task["task_id"], "run_id": task["run_id"], "status": "done", "reply": reply})
                return done_message(await read(req))["id"]

            req, task = await front("明天十点查合成同品牌的代码方案要不要续，也看下备份方案。")
            assert "明天十点" in task["prompt"]
            code = await tool(task, op="upsert", origin="user", title="合成续费·代码讨论", key=due_key,
                              next_look=tomorrow.isoformat(), status="waiting", waiting_for="核对使用情况再决定，不执行续费或取消")
            backup = await tool(task, op="upsert", origin="user", title="合成续费·备份讨论", key=other_key,
                                next_look=tomorrow.isoformat(), status="waiting", waiting_for="只核对备份方案")
            cid, bid = code["concern"]["id"], backup["concern"]["id"]
            mid = await finish(req, task, "合成回执：明天十点查两份，尚未决定或办理。")
            req, task = await front("代码那笔下周再谈，备份照原定。", mid, client=phone)
            assert "下周再谈" in task["prompt"]
            moved = await tool(task, op="upsert", concern_id=cid, next_look=next_week.isoformat(),
                               note="用户改期讨论；实际到期日不变")
            assert datetime.fromisoformat(moved["concern"]["next_look"]) == next_week
            mid = await finish(req, task, "合成回执：只把代码讨论改到下周，实际到期日没变。")

            current = tomorrow
            # First action after the day boundary is a chat claim, not homepage bootstrap.
            req, task = await front("先告诉我实际哪天到期，什么时候再谈。", mid)
            pulse = task["context"].get("pulse_header", "")
            assert all(s in pulse for s in ("合成同品牌 · 代码", "合成同品牌 · 备份", "今天扣费")), pulse
            for linked_id, when in ((cid, next_week), (bid, tomorrow)):
                found = await tool(task, op="get", concern_id=linked_id)
                assert datetime.fromisoformat(found["concern"]["next_look"]) == when
            mid = await finish(req, task, "合成回执：今天是到期日，与下周讨论是两件事。")
            # The native iOS home reads the global side endpoint.
            mobile_home = (await phone.get("/api/chat/side")).json()
            assert {item["id"]: datetime.fromisoformat(item["next_look"])
                    for item in mobile_home["remembers"] if item["id"] in (cid, bid)} == {cid: next_week, bid: tomorrow}
            (tmp_path / "ios-follow-up.json").write_text(json.dumps(mobile_home["remembers"], ensure_ascii=False))


            phone_side = (await phone.get(f"/api/chat/side?thread={tid}")).json()
            web_side = (await web.get(f"/api/chat/side?thread={tid}")).json()
            remembers = {x["id"]: x for x in phone_side["remembers"]}
            assert phone_side["remembers"] == web_side["remembers"]
            assert datetime.fromisoformat(remembers[cid]["next_look"]) == next_week and remembers[cid]["here"]
            assert datetime.fromisoformat(remembers[bid]["next_look"]) == tomorrow
            home = (await web.get("/api/space/bootstrap")).json()["companion_pulse"]
            assert {r["key"]:r["date"] for r in home["due_soon"] if r["key"] in (due_key,other_key)} == {
                due_key:due_date.isoformat(), other_key:due_date.isoformat()}
            async with pool.acquire() as c:
                await living_desk.dismiss_desk_whisper(c, st.sealer, keys=due_key, now_dt=current)
            home_hidden = (await web.get("/api/space/bootstrap")).json()["companion_pulse"]["due_soon"]
            assert due_key not in {r["key"] for r in home_hidden} and other_key in {r["key"] for r in home_hidden}
            still_remembers = (await phone.get(f"/api/chat/side?thread={tid}")).json()["remembers"]
            assert datetime.fromisoformat(next(x["next_look"] for x in still_remembers if x["id"]==cid)) == next_week

            async def run_due(expect, reply):
                async with pool.acquire() as c:
                    await c.execute("UPDATE nijika_bridge_state SET last_seen_at=now() WHERE id=1")
                woke = await schedule.follow_ups(st.brain, current)
                assert [c for c, _ in woke] == [expect]
                assert await schedule.follow_ups(st.brain, current) == []
                task = (await nijika_bridge.poll_and_claim(pool, st.sealer, host="wsl-nijika", lane="bg", wait_sec=0))["task"]
                assert task["context"]["concern_id"] == expect and task["context"]["tell_thread"] == tid
                await nijika_bridge.complete_task(pool, st.sealer, st.brain,
                    {"task_id":task["task_id"], "run_id":task["run_id"], "status":"done", "reply":reply})
                return task

            old = await run_due(bid, "合成备份回执：只查到备份方案，状态待定。")
            assert "备份讨论" in old["prompt"] and "代码讨论" not in old["prompt"]
            current = next_week - timedelta(minutes=1)
            assert await schedule.follow_ups(st.brain, current) == []
            current = next_week
            new = await run_due(cid, "合成代码回执：核对使用情况。尚未决定、未办理、没有外部确认。")
            assert "代码讨论" in new["prompt"] and "备份讨论" not in new["prompt"]
            async with pool.acquire() as c:
                rows = await c.fetch("SELECT id, active, next_renewal FROM manual_subscriptions WHERE id=ANY($1::int[]) ORDER BY id", [first_id,other_id])
                assert [(r["active"],r["next_renewal"]) for r in rows] == [(True,due_date),(True,due_date)]
                msgs = await c.fetch("SELECT parts FROM chat_messages WHERE thread_id=$1 ORDER BY id", tid)
                replies = [plain_chat._parts(st.sealer,m["parts"]) for m in msgs]
                assert str(replies).count("合成备份回执：")==1 and str(replies).count("合成代码回执：")==1
            # The scripted boundary does not treat either user statement
            # as merchant confirmation or perform any cancellation.
            for user_text, note in (
                ("我决定不续代码方案，但还没办理。", "本人决定不续；尚未办理"),
                ("我提交了取消申请，暂时没有商家确认。", "本人报告已提交申请；外部尚未确认"),
            ):
                req, task = await front(user_text, mid)
                recorded = (await tool(task, op="upsert", concern_id=cid, view=note))["concern"]
                assert recorded["status"] == "waiting" and recorded["view"] == note
                assert not recorded["next_look"]
                mid = await finish(req, task, "合成回执：" + note)
            async with pool.acquire() as c:
                state = await c.fetchrow("SELECT active,next_renewal FROM manual_subscriptions WHERE id=$1", first_id)
                assert state["active"] and state["next_renewal"] == due_date
            # Once the owner reports having applied, tracking a provider's
            # reply is a separate evidence check, not the renewal discussion.
            owner = Principal("owner", "isolated")
            async with pool.acquire() as c:
                await c.execute("INSERT INTO mail_accounts(email,refresh_token,scope,connected_by) VALUES('renewal@test','','','test')")
                await c.execute("""INSERT INTO mail_messages(id,account,received_at,thread_id)
                                   VALUES ('request-code','renewal@test',now()-interval '1 day','code-cancel'),
                                          ('request-backup','renewal@test',now()-interval '1 day','backup-cancel')""")
            watch = await nijika_mcp.nijika_concern_op(st, owner, op="watch", watch_kind="reply",
                       watch_anchor="mail:request-code", title="代码方案·等商家确认",
                       waiting_for="商家确认代码方案已取消", next_look="1d")
            assert watch["ok"] and watch["concern"]["status"] == "waiting"
            wid = watch["concern"]["id"]
            async with pool.acquire() as c:
                await c.execute("""INSERT INTO mail_messages(id,account,received_at,thread_id,subject)
                                   VALUES ('ack-code','renewal@test',now(),'code-cancel',$1),
                                          ('confirmed-backup','renewal@test',now(),'backup-cancel',$2)""",
                                st.sealer.seal("只收到取消申请，尚未处理"), st.sealer.seal("另一笔备份方案已取消"))
            candidate = await nijika_mcp.nijika_concern_op(st, owner, op="check", concern_id=wid)
            assert [(item["evidence"], item["subject"]) for item in candidate["candidates"]] == [
                ("mail:ack-code", "只收到取消申请，尚未处理")]
            assert candidate["concern"]["status"] == "waiting"
            wrong = await nijika_mcp.nijika_concern_op(st, owner, op="resolve", concern_id=wid,
                         evidence="mail:confirmed-backup", note="另一笔回执不能结案")
            assert not wrong["ok"]
            async with pool.acquire() as c:
                await c.execute("""INSERT INTO mail_messages(id,account,received_at,thread_id,subject)
                                   VALUES ('confirmed-code','renewal@test',now(),'code-cancel',$1)""",
                                st.sealer.seal("商家确认：代码方案已取消"))
            checked = await nijika_mcp.nijika_concern_op(st, owner, op="check", concern_id=wid)
            matched = next(item for item in checked["candidates"] if item["subject"] == "商家确认：代码方案已取消")
            completed = await nijika_mcp.nijika_concern_op(st, owner, op="resolve", concern_id=wid,
                            evidence=matched["evidence"], note=matched["subject"])
            assert completed["ok"] and completed["concern"]["status"] == "closed"
            assert "mail:confirmed-code" in completed["concern"]["log"][-1]["text"]
            async with pool.acquire() as c:
                assert await c.fetchval("SELECT next_renewal FROM manual_subscriptions WHERE id=$1", first_id) == due_date
            assert gw.calls == []

@pytest.mark.asyncio(loop_scope="session")
async def test_changed_follow_up_does_not_enqueue_the_slot_just_selected(pool, clean, settings, monkeypatch):
    """An edit that commits after the scan but before enqueue owns the slot."""
    brain, st = await _her_world(pool, settings)
    made = await nijika_mcp.nijika_concern_op(st, HER, op="upsert", origin="user", title="合成续费讨论", next_look="5m")
    cid = made["concern"]["id"]
    enqueue = schedule._enqueue_bridge_scheduled_job
    new_time = NOW + timedelta(days=7)
    edits = []

    async def overlap(*args, **kwargs):
        if not edits:
            result = await nijika_mcp.nijika_concern_op(st, HER, op="upsert", concern_id=cid, next_look=new_time.isoformat())
            assert result["ok"], result
            edits.append(result)
        return await enqueue(*args, **kwargs)

    monkeypatch.setattr(schedule, "_enqueue_bridge_scheduled_job", overlap)
    assert await schedule.follow_ups(brain, NOW + timedelta(minutes=6)) == []
    assert len(edits) == 1
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT count(*) FROM nijika_inbox WHERE job='follow_up'") == 0
        assert await c.fetchval("SELECT next_look FROM concerns WHERE id=$1", cid) == new_time
    assert [c for c, _ in await schedule.follow_ups(brain, new_time)] == [cid]
    assert await schedule.follow_ups(brain, new_time) == []

@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("case", ["queued", "claimed", "paused", "stopped", "muted", "same_run"])
async def test_superseded_reminder_preserves_evidence_and_never_alerts(pool, clean, settings, monkeypatch, case):
    from hakoniwa import apns, heart

    brain, st = await _her_world(pool, settings)
    push_attempts = []
    finish_notification = []

    async def fake_push(pool, sealer, brain, told, **kwargs):
        push_attempts.append((told["thread_id"], kwargs.get("text")))

    async def fake_notification(*args, **kwargs):
        finish_notification.append(kwargs["task_id"])

    monkeypatch.setattr(nijika_bridge, "_push_told", fake_push)
    monkeypatch.setattr(apns, "notify_nijika_complete", fake_notification)
    tid, front_run = await _chat_turn(pool, st.sealer, "明天十点看看合成续费账单。")
    other_tid, _ = await _chat_turn(pool, st.sealer, "这一段无关，不应收到提醒。")

    async def front_done(rid):
        async with pool.acquire() as c:
            await c.execute("UPDATE butler_runs SET status='done' WHERE id=$1", rid)
            await c.execute("UPDATE nijika_bridge_state SET busy_run_id=NULL WHERE id=1")

    # Make the first appointment inside the original dialogue.
    tok = nijika_bridge.set_mcp_turn_meta({"run_id": front_run, "lane": "chat"})
    try:
        made = await nijika_mcp.nijika_concern_op(st, HER, op="upsert", key="synthetic:renewal",
                    origin="user", title="合成续费跟进", status="waiting", next_look="1d")
    finally:
        nijika_bridge.reset_mcp_turn_meta(tok)
    cid = made["concern"]["id"]
    await front_done(front_run)
    initial_due = NOW + timedelta(days=1)
    next_due = NOW + timedelta(days=7)
    monkeypatch.setattr(brain, "now_fn", lambda: initial_due + timedelta(minutes=1))
    [(due_id, old_run)] = await schedule.follow_ups(brain, initial_due)
    assert due_id == cid
    async with pool.acquire() as c:
        old_tid = await c.fetchval("SELECT id FROM nijika_inbox WHERE run_id=$1", old_run)

    async def claim():
        return (await nijika_bridge.poll_and_claim(pool, st.sealer, host="wsl-nijika", lane="bg", wait_sec=0))["task"]

    if case != "queued":
        assert (await claim())["task_id"] == old_tid

    owner = Principal("owner", "isolated-second-session")
    if case == "same_run":
        tok = nijika_bridge.set_mcp_turn_meta({"run_id":old_run, "task_id":old_tid, "lane":"bg"})
        try:
            again = await nijika_mcp.nijika_concern_op(st, HER, op="upsert", concern_id=cid,
                         next_look=next_due.isoformat(), note="这轮核对后同一任务合法续约。")
            assert again["ok"]
        finally:
            nijika_bridge.reset_mcp_turn_meta(tok)
    elif case == "muted":
        async with pool.acquire() as c:
            await heart.user_mark(c, st.sealer, cid, "mute", "", initial_due + timedelta(minutes=1))
    elif case in ("paused", "stopped"):
        stopped = await nijika_mcp.nijika_concern_op(st, owner, concern_id=cid,
                          op="pause" if case=="paused" else "resolve", status="dropped")
        assert stopped["ok"]
    else:
        amended = await nijika_mcp.nijika_concern_op(st, owner, op="upsert", concern_id=cid,
                         next_look=next_due.isoformat(), note="改下周，不再催原时点。")
        assert amended["ok"]
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT unread_at FROM chat_threads WHERE id=$1", tid) is None

    if case == "queued":
        assert await claim() is None, "old queued reminder must not start"
    if case=="claimed":
        tok = nijika_bridge.set_mcp_turn_meta({"run_id":old_run,"task_id":old_tid,"lane":"bg"})
        try:
            late_write = await nijika_mcp.nijika_concern_op(st, HER, op="upsert", concern_id=cid,
                             next_look=(next_due+timedelta(days=3)).isoformat())
            assert not late_write["ok"], "obsolete task cannot overwrite the new appointment"
            late_close = await nijika_mcp.nijika_concern_op(st, HER, op="resolve", concern_id=cid)
            assert not late_close["ok"]
        finally:
            nijika_bridge.reset_mcp_turn_meta(tok)


    marker = "合成旧时点回执有独立证据" if case != "same_run" else "合成正常回报与新的跟进"
    old_payload = {"task_id":old_tid, "run_id":old_run, "status":"done", "reply":marker,
                   "tool_calls":[{"name":"listing","ok":True,"detail":"只读合成客观记录 E-17"}]}
    status = await nijika_bridge.complete_task(pool, st.sealer, brain, old_payload)
    assert status["ok"]
    duplicate = await nijika_bridge.complete_task(pool, st.sealer, brain, old_payload)
    assert duplicate.get("already_complete")
    assert (old_tid in finish_notification) == (case == "same_run")
    async with pool.acquire() as c:
        row = await c.fetchrow("SELECT unread_at FROM chat_threads WHERE id=$1", tid)
        raw = await c.fetch("SELECT parts FROM chat_messages WHERE thread_id=$1 ORDER BY id", tid)
        messages = str([plain_chat._parts(st.sealer,r["parts"]) for r in raw])
        if case == "same_run":
            assert messages.count(marker)==1 and row["unread_at"] and push_attempts == [(tid,marker)]
        else:
            assert marker not in messages and row["unread_at"] is None and push_attempts == []
        assert await c.fetchval("SELECT unread_at FROM chat_threads WHERE id=$1", other_tid) is None
        if case != "queued":
            assert st.sealer.open(await c.fetchval("SELECT reply FROM nijika_inbox WHERE id=$1", old_tid)) == marker
            assert "E-17" in st.sealer.open(await c.fetchval("SELECT transcript FROM butler_runs WHERE id=$1", old_run))


    if case in ("paused", "stopped", "muted"):
        assert await schedule.follow_ups(brain,next_due) == []
        return
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT next_look FROM concerns WHERE id=$1", cid) == next_due
        await c.execute("UPDATE nijika_bridge_state SET last_seen_at=now() WHERE id=1")
    assert await schedule.follow_ups(brain,next_due-timedelta(seconds=1)) == []
    assert [x for x,_ in await schedule.follow_ups(brain,next_due)] == [cid]
    assert await schedule.follow_ups(brain,next_due) == []
    new = await claim()
    assert new["context"]["tell_thread"]==tid and new["task_id"]!=old_tid
    tok = nijika_bridge.set_mcp_turn_meta({"run_id":new["run_id"], "task_id":new["task_id"], "lane":"bg"})
    try:
        fresh_evidence = await nijika_mcp.nijika_concern_op(st, HER, op="upsert", concern_id=cid,
                             view="新时点核对到了新的合成证据，不是重复播报。")
        assert fresh_evidence["ok"]
    finally:
        nijika_bridge.reset_mcp_turn_meta(tok)
    result = {"task_id":new["task_id"], "run_id":new["run_id"], "status":"done", "reply":"合成改期后的唯一回报"}
    await nijika_bridge.complete_task(pool, st.sealer, brain, result)
    await nijika_bridge.complete_task(pool, st.sealer, brain, result)
    assert push_attempts.count((tid,result["reply"]))==1
    assert finish_notification.count(new["task_id"])==1
    async with pool.acquire() as c:
        raw = await c.fetch("SELECT parts FROM chat_messages WHERE thread_id=$1", tid)
        assert str([plain_chat._parts(st.sealer,r["parts"]) for r in raw]).count(result["reply"])==1


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("legacy", [False, True])
async def test_entrusted_follow_up_marks_do_not_train_outreach(pool, chat_clean, settings, monkeypatch, legacy):
    """同一对话同一句回报，只让她自己发起的探访参与打扰偏好学习。"""
    from unittest.mock import AsyncMock
    from hakoniwa import apns, growth, interrupt_bandit

    brain, st = await _her_world(pool, settings)
    monkeypatch.setattr(nijika_bridge, "_push_told", AsyncMock())
    monkeypatch.setattr(apns, "notify_nijika_complete", AsyncMock())
    tid, run = await _chat_turn(pool, st.sealer, "【验收】请帮我跟进两件事。")
    ids = []
    for i, mode in enumerate(("self", "user", "watch"), 1):
        options = (dict(op="watch", watch_kind="delivery", waiting_for="合成回执")
                   if mode == "watch" else dict(op="upsert", origin=mode))
        made = await nijika_mcp.nijika_concern_op(
            st, HER, **options, title=f"合成回看 {i}", next_look=f"{5*i}m",
        )
        ids.append(made["concern"]["id"])
    async with pool.acquire() as c:
        await c.execute("DELETE FROM settings WHERE key=$1", interrupt_bandit.SETTINGS_KEY)
        await c.execute("UPDATE butler_runs SET status='done' WHERE id=$1", run)
        await c.execute("UPDATE nijika_bridge_state SET busy_run_id=NULL WHERE id=1")

    messages = []
    for i, cid in enumerate(ids, 1):
        assert [item[0] for item in await schedule.follow_ups(brain, NOW + timedelta(minutes=5*i))] == [cid]
        task = (await nijika_bridge.poll_and_claim(pool, st.sealer, host="wsl-nijika", wait_sec=0, lane="bg"))["task"]
        assert task["context"]["concern_id"] == cid
        await nijika_bridge.complete_task(pool, st.sealer, brain, {
            "task_id": task["task_id"], "status": "done", "reply": "合成记录有新进展。",
        })
        async with pool.acquire() as c:
            mid = await c.fetchval(
                """SELECT r.message_id FROM her_reach_log r JOIN chat_messages m ON m.id=r.message_id
                   WHERE m.thread_id=$1 AND r.subject_key=$2 AND r.held=''""", tid, f"concern:{cid}",
            )
            assert mid
            messages.append(mid)
    async with pool.acquire() as c:
        if legacy:
            # 旧版将用户约定和 watch 回报都记作 follow_up，但保留了原关联。
            await c.execute("UPDATE her_reach_log SET tell_class='follow_up' WHERE message_id=ANY($1::bigint[])", messages)
        else:
            classes = await c.fetch("SELECT tell_class FROM her_reach_log WHERE message_id=ANY($1::bigint[]) ORDER BY id", messages)
            assert [r[0] for r in classes] == ["follow_up", "reply_back", "reply_back"]
            assert (await interrupt_bandit.summary(c))["pending"] == 1
        await c.execute("UPDATE chat_messages SET created_at=now()-interval '3 hours' WHERE id=$1", messages[0])
        x, _ = await interrupt_bandit.extract_context(c, st.sealer)
        assert 0.49 <= x[5] <= 0.51, "最近的受托回报不能缩短自主探访的间隔"
        # 延迟标记一条受托回报「别发这种」、另一条「懂我」；交付本身可评，不代表接受/拒绝主动搭话。
        for mid, verdict in zip(messages[1:], ("dont", "got")):
            assert (await growth.set_mark(c, mid, verdict, sealer=st.sealer))["mark"] == verdict
            assert (await interrupt_bandit.summary(c))["updates"] == 0
            assert (await interrupt_bandit.extract_context(c, st.sealer))[1]["accept_rate"] == 0.5
        await growth.set_mark(c, messages[0], "got", sealer=st.sealer)
        assert (await interrupt_bandit.summary(c))["updates"] == 1
        assert (await interrupt_bandit.extract_context(c, st.sealer))[1]["accept_rate"] == 0.6
        if legacy:
            # 同条消息另有主动来源，仍不拿混合评价学习。已失去关联的旧记录也不猜。
            await growth.log_reach(c, st.sealer, message_id=messages[1], held="", tell_class="event", sources=[], text="")
            await c.execute("UPDATE her_reach_log SET subject_key='' WHERE message_id=$1", messages[2])
            for mid in messages[1:]:
                await growth.set_mark(c, mid, "got", sealer=st.sealer)
            assert (await interrupt_bandit.summary(c))["updates"] == 1
            assert (await interrupt_bandit.extract_context(c, st.sealer))[1]["accept_rate"] == 0.6


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("origin", ["streaming", "deleted", "unbound", "unsolicited"])
async def test_scheduled_follow_up_cannot_move_to_main_chat(pool, clean, settings, monkeypatch, origin):
    from unittest.mock import AsyncMock

    brain, st = await _her_world(pool, settings)
    push = AsyncMock()
    monkeypatch.setattr(nijika_bridge, "_push_told", push)
    async with pool.acquire() as c:
        main = await plain_chat.her_thread(c, st.sealer)
    tid, rid = await _chat_turn(pool, st.sealer, "【验收】稍后核对合成订阅。")
    assert main != tid
    made = await nijika_mcp.nijika_concern_op(
        st, HER, op="upsert", origin="self" if origin == "unsolicited" else "user", title="合成订阅", next_look="5m")
    await pool.execute("UPDATE butler_runs SET status='done' WHERE id=$1", rid)
    await pool.execute("UPDATE nijika_bridge_state SET busy_run_id=NULL")
    if origin == "unbound":
        await pool.execute("UPDATE concerns SET tell_thread=NULL WHERE id=$1", made["concern"]["id"])
    due = NOW + timedelta(minutes=5)
    assert [i for i, _ in await schedule.follow_ups(brain, due)] == [made["concern"]["id"]]
    task = (await nijika_bridge.poll_and_claim(pool, st.sealer, host="test", lane="bg", wait_sec=0))["task"]
    assert task["job"] == "follow_up" and task["context"].get("tell_thread") == (None if origin == "unbound" else tid)
    if origin != "deleted":
        await pool.execute("""INSERT INTO chat_messages(thread_id,role,speaker,status)
                              VALUES ($1,'assistant','nijika','streaming')""", tid)
    else:
        await pool.execute("DELETE FROM chat_threads WHERE id=$1", tid)
    result = {"task_id": task["task_id"], "status": "done", "reply": "【验收】已查到使用记录。"}
    assert (await nijika_bridge.complete_task(pool, st.sealer, brain, result))["ok"]
    assert (await nijika_bridge.complete_task(pool, st.sealer, brain, result))["already_complete"]
    expected = {"streaming": [tid], "deleted": [], "unbound": [main], "unsolicited": [main]}[origin]
    assert [r["thread_id"] for r in await pool.fetch(
        "SELECT thread_id FROM chat_messages WHERE run_id=$1", task["run_id"])] == expected
    assert [r["id"] for r in await pool.fetch("SELECT id FROM chat_threads WHERE unread_at IS NOT NULL")] == expected
    assert [call.args[3]["thread_id"] for call in push.await_args_list] == expected


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("later", [19, 20])
async def test_watched_mail_resolution_rechecks_known_receipt_outside_preview(pool, clean, settings, later):
    """已核对的同单凭据不能因后来件被挤掉；明确编号也不能串单或绕过授权。"""
    _, st = await _her_world(pool, settings)
    owner = Principal("owner", "isolated")
    op = nijika_mcp.nijika_concern_op
    async with pool.acquire() as c:
        await c.execute("""INSERT INTO mail_accounts(email,refresh_token,scope,connected_by)
            VALUES ('a@test','','','test'), ('b@test','','','test')""")
        await c.execute("""INSERT INTO mail_messages(id,account,received_at,thread_id)
            VALUES ('orig','a@test',now()-interval '1 day','code')""")
    made = await op(st, owner, op="watch", title="续费取消", watch_kind="reply",
                    watch_anchor="mail:orig", waiting_for="商家确认已办理", next_look="5m")
    cid = made["concern"]["id"]
    async with pool.acquire() as c:
        await c.execute("""INSERT INTO mail_messages(id,account,received_at,thread_id,subject) VALUES
            ('confirmed','a@test',now(),'code',$1), ('other','a@test',now(),'backup',$1),
            ('wrong-account','b@test',now(),'code',$1), ('before','a@test',now()-interval '1 hour','code',$1)""",
            st.sealer.seal("合成：确认已取消"))
    first = await op(st, owner, op="check", concern_id=cid)
    receipt, = first["candidates"]
    assert receipt["evidence"] == "mail:confirmed"
    async with pool.acquire() as c:
        await c.execute("""INSERT INTO mail_messages(id,account,received_at,thread_id)
            SELECT 'later-' || n, 'a@test', now(), 'code' FROM generate_series(1,$1::int) n""", later)
    recent = await op(st, owner, op="check", concern_id=cid)
    assert len(recent["candidates"]) == 20
    assert (receipt in recent["candidates"]) == (later == 19)
    args = dict(op="resolve", concern_id=cid, note=receipt["subject"])
    for bad in ("other", "wrong-account", "before", "missing"):
        assert not (await op(st, owner, **args, evidence="mail:" + bad))["ok"]
    with pytest.raises(PermissionError):
        await op(st, HER, **args, evidence=receipt["evidence"])
    result = await op(st, owner, **args, evidence=receipt["evidence"])
    assert result["ok"] and result["concern"]["status"] == "closed"
    assert receipt["evidence"] in result["concern"]["log"][-1]["text"]


@pytest.mark.asyncio(loop_scope="session")
async def test_watched_refund_resolution_rechecks_known_receipt_outside_preview(pool, clean, settings):
    _, st = await _her_world(pool, settings)
    owner = Principal("owner", "isolated")
    op = nijika_mcp.nijika_concern_op
    made = await op(st, owner, op="watch", watch_kind="refund", watch_anchor="ledger:applepay:Demo|1200|JPY",
                    title="合成退款", waiting_for="原退款入账", next_look="5m")
    cid = made["concern"]["id"]
    async with pool.acquire() as c:
        await c.execute("""INSERT INTO transactions(direction,merchant,amount,currency,created_by,source,ext_id,on_date)
            VALUES ('收入','Demo',1200,'JPY','test','csv','confirmed',(now() AT TIME ZONE 'Asia/Tokyo')::date)""")
    receipt, = (await op(st, owner, op="check", concern_id=cid))["candidates"]
    async with pool.acquire() as c:
        await c.execute("""INSERT INTO transactions(direction,merchant,amount,currency,created_by,source,ext_id,on_date)
            SELECT '收入','Demo',1200,'JPY','test','csv','later-' || n,(now() AT TIME ZONE 'Asia/Tokyo')::date
            FROM generate_series(1,10) n""")
        wrong = await c.fetchval("""INSERT INTO transactions(direction,merchant,amount,currency,created_by,source,ext_id,on_date)
            VALUES ('支出','Demo',1200,'JPY','test','csv','debit',(now() AT TIME ZONE 'Asia/Tokyo')::date) RETURNING id""")
    recent = await op(st, owner, op="check", concern_id=cid)
    assert len(recent["candidates"]) == 10 and receipt not in recent["candidates"]
    args = dict(op="resolve", concern_id=cid, note="核对合成退款凭据")
    assert not (await op(st, owner, **args, evidence=f"transaction:{wrong}"))["ok"]
    assert (await op(st, owner, **args, evidence=receipt["evidence"]))["ok"]

@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("terminal", ["closed", "dropped"])
async def test_late_pause_resume_cannot_reopen_resolved_watch(pool, clean, settings, terminal):
    _, st = await _her_world(pool, settings)
    owner = Principal("owner", "isolated")
    op = nijika_mcp.nijika_concern_op
    async with pool.acquire() as c:
        await c.execute("INSERT INTO mail_accounts(email,refresh_token,scope,connected_by) VALUES('a@test','','','test')")
        await c.execute("""INSERT INTO mail_messages(id,account,received_at,thread_id)
            VALUES ('orig','a@test',now()-interval '1 day','code')""")
    made = await op(st, owner, op="watch", title="合成续费", watch_kind="reply", watch_anchor="mail:orig",
                    waiting_for="取消确认", next_look="1d")
    cid = made["concern"]["id"]
    async with pool.acquire() as c:
        await c.execute("""INSERT INTO mail_messages(id,account,received_at,thread_id,subject)
            VALUES ('confirmed','a@test',now(),'code',$1)""", st.sealer.seal("合成：已办理"))
    done = await op(st, owner, op="resolve", concern_id=cid, status=terminal,
                    evidence="mail:confirmed", note="合成：已办理" if terminal == "closed" else "停止跟进")
    assert done["ok"] and done["concern"]["status"] == terminal
    paused = await op(st, owner, op="pause", concern_id=cid)
    await op(st, owner, op="resume", concern_id=cid)
    current = (await op(st, owner, op="get", concern_id=cid))["concern"]
    active = await op(st, owner, op="list")
    assert current["status"] == terminal and current["log"] == done["concern"]["log"]
    assert cid not in {item["id"] for item in active["concerns"]}
    assert not paused["ok"]
