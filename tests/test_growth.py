"""成长回路第 0 步（hakoniwa/growth.py，2026-11-22）。

用户当天：「要该怎么去建立这个回馈体系 让我能够有从下手有地方反馈」。三件事各有一组用例：
他能在她说的某一句话上点「懂我 / 没懂 / 别发这种」，不满意的要有下场；她想先开口时过一道闸（运行上的事、她自己说了不打扰的、
同一件事又说一遍的不发，拦下的记一笔）；成长页的数只有一个出处，量不到的记 0 分。
"""

from __future__ import annotations

import pytest

from hakoniwa import events, growth, http_core, nijika_bridge, nijika_inner, plain_chat, streams

from test_butler import FakeLLM, TODAY, make_brain
from test_plain_chat import Gateway, chat_clean, running  # noqa: F401  chat_clean 是夹具


async def _env(pool, settings):
    brain, _ = await make_brain(pool, settings, FakeLLM(["ok"]))
    env = events.Env(pool, brain.sealer, settings, None, brain, None, lambda: TODAY)
    async with pool.acquire() as c:
        await nijika_bridge.ensure_state_row(c)
        await c.execute("UPDATE nijika_bridge_state SET host='wsl-nijika', last_seen_at=now() WHERE id=1")
    return env, brain


async def _wake_with(env, brain, source: str, kind: str, title: str, reply: str) -> None:
    """来一件要她看的急事（和 event_coalescer 当场交给她时带的是同一份上下文）→ 她看完回了 reply。"""
    async with env.pool.acquire() as c:
        await nijika_bridge.enqueue_task(
            c, env.sealer, task_kind="agent_note", prompt=f"[{source}/{kind}] {title}", sender="event_coalescer", priority="urgent",
            context={"signal_kind": "urgent_event", "source": source, "kind": kind, "title": title, "summary": "", "tell": True},
            persist_history=False)
    task = (await nijika_bridge.poll_and_claim(env.pool, env.sealer, host="wsl-nijika", wait_sec=0, lane="bg"))["task"]
    assert task is not None and task["context"]["tell"] is True
    await nijika_bridge.complete_task(env.pool, env.sealer, brain, {"task_id": task["task_id"], "status": "done", "reply": reply})


def test_what_woke_her_is_sorted_into_ops_or_life():
    assert growth.classify({"signal_kind": "urgent_event", "source": "watch", "kind": "down", "title": "集换社连不上"})[0] == "ops"
    assert growth.classify({"items": [{"source": "loop", "kind": "run-notice"}, {"source": "ops", "kind": "unit-failed"}]})[0] == "ops"
    assert growth.classify({"items": [{"source": "watch", "kind": "up"}, {"source": "mail", "kind": "bill"}]})[0] == "event"   # 掺着信就不算
    assert growth.classify({"signal_kind": "urgent_event", "source": "nenrin", "kind": "fact.created", "title": "手册写了恢复通知"})[0] == "ops"
    assert growth.classify({"signal_kind": "urgent_event", "source": "nenrin", "kind": "fact.created", "title": "待用户：留哪一版表盘"})[0] == "event"
    assert growth.classify({}, job="follow_up")[0] == "follow_up" and growth.classify({}, sender="soak-guardian")[0] == "ops"


@pytest.mark.asyncio(loop_scope="session")
async def test_ops_news_is_held_back_and_life_news_reaches_him(pool, clean, settings):
    env, brain = await _env(pool, settings)

    async def said() -> int:
        async with pool.acquire() as c:
            return await c.fetchval("SELECT count(*) FROM chat_messages WHERE role='assistant'")

    # 2026-12-16 v2.1 Step 1：纯系统运维事件（ops）物理分流移出虹夏陪伴对话（记入 her_reach_log held='ops'）；
    # 真实生活消息照常送达，不再用旧 bigram 拦重；虹夏主动返回（不打扰）照旧安静不发。
    await _wake_with(env, brain, "watch", "down", "集换社接口超时", "集换社现在是通的，刚才两下超时是它自己慢。staging 回了 200，十秒出头才吐完。")
    assert await said() == 0
    await _wake_with(env, brain, "watch", "down", "瞬时抖动", "（不打扰）")
    assert await said() == 0
    await _wake_with(env, brain, "mail", "school", "导师改了周三见面的时间", "导师把周三的见面改到下午三点了，日历我已经改好。")
    assert await said() == 1                                                        # 信：照发
    await _wake_with(env, brain, "mail", "school", "导师又发了一封", "导师把周三的见面改到下午三点了，日历已经改好，你不用动。")
    assert await said() == 2                                                        # 阶段 2 解绑：不再用 bigram 硬拦截生活消息
    async with pool.acquire() as c:
        rows = await c.fetch("SELECT held, tell_class, message_id, body FROM her_reach_log ORDER BY id")
        assert [(r["held"], r["tell_class"]) for r in rows] == [("ops", "ops"), ("", "event"), ("", "event")]
        assert rows[0]["message_id"] is None and all(r["message_id"] is not None for r in rows[1:])
        held = await growth.held_back(c, env.sealer)
        assert held["count"] == 1
        look = await nijika_inner.lookback(c, env.sealer)
        assert look["held_back"]["count"] == 1


@pytest.mark.asyncio(loop_scope="session")
async def test_his_mark_on_her_words_is_kept_shown_to_her_and_needs_an_answer(pool, chat_clean, settings, monkeypatch):
    gw = Gateway()
    async with running(settings, monkeypatch, gw) as ac:
        async with pool.acquire() as c:
            sealer = http_core.state.sealer
            posted = await plain_chat.post_from_her(c, sealer, text="都快两点啦，看完就早点睡吧～")
            mid, tid = posted["message_id"], posted["thread_id"]
            await growth.log_reach(c, sealer, message_id=mid, held="", tell_class="event", sources=[], text="")
            mine = await c.fetchval(
                "INSERT INTO chat_messages(thread_id, parent_id, role, speaker, parts, status, finished_at) VALUES ($1, $2, 'user', 'user', $3, 'done', now()) RETURNING id",
                tid, mid, plain_chat._seal_parts(sealer, [{"type": "text", "text": "嗯"}]))

        cursor = streams.space_seq()
        assert (await ac.put(f"/api/chat/messages/{mid}/mark", json={"verdict": "nope"})).status_code == 400
        assert (await ac.put(f"/api/chat/messages/{mine}/mark", json={"verdict": "got"})).status_code == 404    # 只能点她说的话
        assert (await ac.put(f"/api/chat/messages/{mid}/mark", json={"verdict": "missed"})).json() == {"message_id": mid, "mark": "missed"}
        changes = [ev["data"] for ev in streams.recent_space_events(cursor) if ev["event"] == "resource_changed"]
        assert changes == [{"collection": "growth", "reason": "chat_message_mark"}]
        msgs = {m["id"]: m for m in (await ac.get(f"/api/chat/threads/{tid}")).json()["messages"]}
        assert msgs[mid]["mark"] == "missed" and "mark" not in msgs[mine]

        async with pool.acquire() as c:
            look = await nijika_inner.lookback(c, sealer)
            pair = next(p for p in look["pairs"] if p["message_id"] == mid)
            assert pair["his_mark"] == "没懂" and [m["message_id"] for m in look["marks_waiting"]] == [mid]
            assert (await growth.marks_block(c, sealer))["counts"] == {"懂我": 0, "没懂": 1, "别发这种": 0}
        st = http_core.state
        assert (await nijika_inner.op(st, op="answer_mark", item_id=mid, text=""))["ok"] is False
        assert (await nijika_inner.op(st, op="answer_mark", item_id=mid, text="你讲完自己的事，我不该拿催睡收尾。以后这种时候不提睡觉。", about="催睡收尾"))["ok"] is True
        async with pool.acquire() as c:
            assert (await nijika_inner.lookback(c, sealer))["marks_waiting"] == []
            assert "不提睡觉" not in await c.fetchval("SELECT handled_note FROM chat_message_marks WHERE message_id=$1", mid)   # 下场封存

        page = (await ac.get("/api/growth")).json()
        one = page["marks"]["recent"][0]
        assert one["label"] == "没懂" and "不提睡觉" in one["answer"] and "waiting_hours" not in one
        assert page["sampled_at"] and "pairs" not in page and "rings" not in page
        reach = next(o for o in page["outcomes"] if o["key"] == "reach")
        assert (reach["n"], reach["d"]) == (0, 1)    # 她先开口一次；他回了「嗯」但点了「没懂」：不算接住

        # 改主意：原来的下场作废，重新等；收回：这句话上不再有反馈
        assert (await ac.put(f"/api/chat/messages/{mid}/mark", json={"verdict": "dont"})).json()["mark"] == "dont"
        async with pool.acquire() as c:
            assert [m["his_mark"] for m in (await nijika_inner.lookback(c, sealer))["marks_waiting"]] == ["dont"]
        assert (await ac.put(f"/api/chat/messages/{mid}/mark", json={"verdict": ""})).json()["mark"] is None
        async with pool.acquire() as c:
            assert await c.fetchval("SELECT count(*) FROM chat_message_marks") == 0
        old = await ac.get("/growth")   # 头一天单独那一页的地址：跳到空间里的成长页
        assert old.status_code == 302 and old.headers["location"] == "/#/space/growth"


@pytest.mark.asyncio(loop_scope="session")
async def test_persona_feedback_does_not_enter_nijika_growth(pool, chat_clean, settings, monkeypatch):
    """反馈归属由服务端消息作者决定，不能只依赖页面隐藏按钮。"""
    gw = Gateway()
    async with running(settings, monkeypatch, gw) as ac:
        async with pool.acquire() as c:
            sealer = http_core.state.sealer
            primary = await plain_chat.post_from_her(c, sealer, text="虹夏的正常回应")
            tid = await c.fetchval("INSERT INTO chat_threads(title) VALUES ($1) RETURNING id", sealer.seal('角色对话'))
            pid = 'card_' + 'a' * 24
            await c.execute("INSERT INTO persona_cards(id,card_sealed,status,thread_id) VALUES ($1,$2,'active',$3)", pid, sealer.seal('{"name":"栞","description":"喜欢读书"}'), tid)
            secondary = await c.fetchval(
                "INSERT INTO chat_messages(thread_id,role,speaker,parts,status) VALUES ($1,'assistant',$2,$3,'done') RETURNING id",
                tid, pid, plain_chat._seal_parts(sealer,[{'type':'text','text':'只属于栞的回应'}]))
        # The real endpoint must stop before the feedback write and its learning side effects.
        for verdict in ('got', 'missed', 'dont'):
            assert (await ac.put(f'/api/chat/messages/{secondary}/mark',json={'verdict':verdict})).status_code == 404
        assert (await ac.put(f"/api/chat/messages/{primary['message_id']}/mark",json={'verdict':'got'})).status_code == 200
        async with pool.acquire() as c:
            assert await c.fetchval('SELECT count(*) FROM chat_message_marks WHERE message_id=$1',secondary)==0
            assert await growth.set_mark(c,secondary,'missed',sealer=sealer) is None
            recent = await growth.recent_marks(c,sealer)
            assert [m['message_id'] for m in recent] == [primary['message_id']]


@pytest.mark.asyncio(loop_scope="session")
async def test_friction_receipts_distinguish_shared_prefixes(pool, settings, monkeypatch):
    import httpx
    from starlette.applications import Starlette

    from hakoniwa.auth import Principal, SCOPES
    from hakoniwa.seal import Sealer

    class Login:
        async def principal(self, *args):
            return Principal("owner", "synthetic-test", frozenset(SCOPES), via="dev")

    st = http_core.state
    monkeypatch.setattr(st, "pool", pool, raising=False)
    monkeypatch.setattr(st, "sealer", Sealer(settings.seal_key.get_secret_value()), raising=False)
    monkeypatch.setattr(st, "auth", Login(), raising=False)
    prefix = "这是同一段合成操作步骤。" * 10
    first_note, second_note = prefix + "搜索结果不见了", prefix + "播放按钮不能点击"

    app = Starlette(routes=growth.routes())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as ac:
        async def report(summary, key=None):
            body = {"kind": "user_friction", "module": "synthetic-receipt", "summary": summary}
            if key is not None:
                body["key"] = key
            response = await ac.post("/api/growth/friction", json=body)
            assert response.status_code == 200
            return response.json()["signal"]

        first = await report(first_note)
        second = await report(second_note)
        duplicate = await report(first_note)
        assert first["id"] != second["id"]
        assert duplicate["id"] == first["id"] and duplicate["hits"] == 2

        explicit = await report(first_note, "stable-test-key")
        assert (await report(second_note, "stable-test-key"))["id"] == explicit["id"]

    proposal_a = await growth.her_op(st, op="propose_improvement", kind="synthetic-receipt", text=first_note)
    proposal_b = await growth.her_op(st, op="propose_improvement", kind="synthetic-receipt", text=second_note)
    assert proposal_a["signal"]["id"] != proposal_b["signal"]["id"]

    named_a = await growth.her_op(st, op="propose_improvement", kind="synthetic-receipt", text=first_note, about="group")
    named_b = await growth.her_op(st, op="propose_improvement", kind="synthetic-receipt", text=second_note, about="group")
    assert named_a["signal"]["id"] == named_b["signal"]["id"]

    async with pool.acquire() as conn:
        rows = await growth.list_open_friction(conn, st.sealer)
        receipts = {row["id"]: row for row in rows if row["module"] == "synthetic-receipt"}
        assert receipts[first["id"]]["summary"] == first_note
        assert receipts[second["id"]]["summary"] == second_note
        assert receipts[explicit["id"]]["key"] == growth._make_dedupe_key(
            "user_friction", "synthetic-receipt", "stable-test-key",
        )
        assert all(prefix not in row["key"] for row in receipts.values())
        result = await growth.resolve_friction_signal(conn, st.sealer, signal_id=first["id"], status="dismissed")
        assert result["ok"]
        remaining = await growth.list_open_friction(conn, st.sealer)
        open_ids = {row["id"] for row in remaining}
        assert first["id"] not in open_ids and second["id"] in open_ids
        await conn.execute("DELETE FROM space_friction_signals WHERE module = 'synthetic-receipt'")


def test_growth_retired_quiz_and_21pt_ring_remnants_stay_gone():
    """Step 2.4 瘦身防腐：机械 21 分五环、二选一题库展示与旧配额闸门死代码不再回流，同时保留投递去重与运维分流核心接口。"""
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    assert not hasattr(growth, "GATE_KEY")
    assert not hasattr(growth, "_is_ops_item")
    for required in (
        "ops_protection_flags",
        "is_pure_ops_item",
        "prepare_proactive_delivery",
        "log_reach",
        "set_mark",
        "answer_mark",
        "fermi_examples",
        "record_friction_signal",
    ):
        assert callable(getattr(growth, required)), f"核心保护接口 {required} 不可删除"

    js_src = (root / "hakoniwa/static/space/growth-view.js").read_text(encoding="utf-8")
    assert "HELD_WHY" not in js_src
    assert "条规矩" not in js_src

    css_src = (root / "hakoniwa/static/space/space-growth.css").read_text(encoding="utf-8")
    for retired in (".sp-growth-rings", ".sp-growth-dots", ".sp-growth-pair", ".sp-growth-props", ".sp-growth-level"):
        assert retired not in css_src, f"已退役样式 {retired} 不应残留"

