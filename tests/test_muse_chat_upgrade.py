"""缪斯式对话体验升级回归测试（2026-11-23，年轮 ref / ref / ref）。

覆盖：
1. 快慢推理分档（select_reasoning_effort）与禁用普通对话空转 skill_view('hakoniwa-companion')；
2. 实时思考流（thinking_delta → SSE 快照 → 封存落库为 thinking 部件）与过滤底层探测工具；
3. 主对话长历史按消息窗口分页加载（?limit=&before_id=）；
4. 本人对话派出的后台事项办结后自动回原会话报信（user_origin + reply_back 免占主动打扰配额，不打扰则静默）；
5. 右侧面板按当前对话内容匹配相关画像与备忘记忆。
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest

WSL_DIR = Path(__file__).resolve().parents[1] / "deploy" / "runtime"
if str(WSL_DIR) not in sys.path:
    sys.path.insert(0, str(WSL_DIR))

import nijika_turn_blocks as turn_blocks  # noqa: E402
from hakoniwa import growth, nijika_bridge, plain_chat, server  # noqa: E402
from test_plain_chat import Gateway, chat_clean, new_thread, parse, read, running, started, use_fake_brain  # noqa: E402, F401


def test_select_reasoning_effort_gears_and_autonomy_guard():
    # 默认全量保留高思考力（短句/日常办事/工程/后台均默认 high），不再靠 80 字关键词正则把主对话降档成 low
    for sample in (
        "今天有点累",
        "早上好",
        "订单号是多少",
        "前几天的那个询问工单 有回复吗",
        "完整的订单号不是都发给你过的吗",
        "你看见我刚刚出门的轨迹了吗",
    ):
        assert turn_blocks.select_reasoning_effort(kind="user_chat", job="ask", prompt=sample) == "high"
    assert turn_blocks.select_reasoning_effort(
        kind="user_chat", job="ask", prompt="早上好\n\n【他这会儿在看】架构规划设计方案对比评估", user_text_length=3
    ) == "high"
    assert turn_blocks.select_reasoning_effort(
        kind="user_chat",
        job="ask",
        prompt="帮我对比一下这两种数据库分表方案的利弊和迁移风险",
        context={"depth": "auto", "use_deep": True},
    ) == "high"
    assert turn_blocks.select_reasoning_effort(
        kind="user_chat", job="mentor", prompt="理理思绪", context={}
    ) == "high"
    assert turn_blocks.select_reasoning_effort(
        kind="user_chat", job="ask", prompt="深想一下", context={"depth": "deep", "use_deep": True}
    ) == "high"
    assert turn_blocks.select_reasoning_effort(
        kind="agent_note", job="subconscious", prompt="后台查账", context={}
    ) == "high"
    assert turn_blocks.select_reasoning_effort(
        kind="hand_callback", job="hands", prompt="验收完成", context={}
    ) == "high"
    assert turn_blocks.select_reasoning_effort(
        kind="scheduled_job", job="desk", prompt="摆台面", context={}
    ) == "high"
    # 用户/调用方显式选挡优先
    assert turn_blocks.select_reasoning_effort(
        kind="user_chat", job="ask", prompt="随便聊聊", context={"effort": "deep"}
    ) == "high"
    assert turn_blocks.select_reasoning_effort(
        kind="user_chat", job="ask", prompt="帮我做完整架构方案设计", context={"effort": "fast"}
    ) == "low"
    assert turn_blocks.select_reasoning_effort(
        kind="user_chat", job="ask", prompt="简短回答", context={"effort": "medium"}
    ) == "medium"
    assert turn_blocks.select_reasoning_effort(
        kind="user_chat", job="ask", prompt="极速", context={"effort": "none"}
    ) == "none"
    # 主对话已归还完整工具集，仅确实耗时的多步后台活交潜意识
    assert "skill_view('hakoniwa-companion')" not in turn_blocks.USER_CHAT_AUTONOMY_RULE
    assert "hakoniwa_subconscious" in turn_blocks.USER_CHAT_AUTONOMY_RULE


@pytest.mark.asyncio(loop_scope="session")
async def test_live_thinking_stream_effort_param_and_plumbing_filter(pool, chat_clean, settings, monkeypatch):
    monkeypatch.setattr(plain_chat, "NIJIKA_POLL", 0.01)
    async with running(settings, monkeypatch, Gateway()) as ac:
        # 家里在线：走真实 brain.start + nijika_bridge 认领/进度/结案全链路
        async with pool.acquire() as c:
            await c.execute("UPDATE nijika_bridge_state SET host='wsl-test', last_seen_at=now() WHERE id=1")
        tid = await new_thread(ac)
        req_task = asyncio.create_task(
            ac.post(f"/api/chat/threads/{tid}/messages", json={"parent_id": None, "text": "帮我推演一下缓存一致性方案", "effort": "deep"})
        )
        claimed = None
        for _ in range(40):
            res = await nijika_bridge.poll_and_claim(pool, server.state.sealer, host="wsl-test", wait_sec=0, lane="chat")
            claimed = res.get("task") if isinstance(res, dict) else None
            if claimed:
                break
            await asyncio.sleep(0.03)
        assert claimed is not None and claimed["context"].get("effort") == "deep"

        await nijika_bridge.apply_progress(
            pool,
            server.state.brain,
            {"task_id": claimed["task_id"], "run_id": claimed["run_id"], "phase": "thinking", "thinking_delta": "先梳理读写路径与失效窗口"},
        )
        await asyncio.sleep(0.08)
        await nijika_bridge.complete_task(
            pool,
            server.state.sealer,
            server.state.brain,
            {
                "task_id": claimed["task_id"],
                "run_id": claimed["run_id"],
                "status": "done",
                "thinking": "先梳理读写路径与失效窗口\n再比较双删与订阅 binlog 的取舍",
                "reply": "推荐采用旁路缓存配合异步失效订阅。",
                "tool_calls": [
                    {"name": "tool_search", "ok": True},
                    {"name": "hakoniwa_nijika_recall", "ok": True, "summary": "翻了架构笔记"},
                ],
                "usage": {"tokens_in": 120, "tokens_out": 80},
            },
        )
        # A reader can see the database commit before the progress map is cleared.
        brain = server.state.brain
        with monkeypatch.context() as patch:
            patch.setitem(brain.live_runs, claimed["run_id"], {"thinking": "先梳理读写路径与失效窗口"})
            final = await brain.result(claimed["run_id"])
            assert final["status"] == "done" and final["live"] is None
            assert final["thinking"].endswith("再比较双删与订阅 binlog 的取舍")
            assert final["tool_log"]
        resp = await asyncio.wait_for(req_task, 5)
        evs = parse(resp.text)
        nijika_snaps = [payload for _, kind, payload in evs if kind == "nijika"]
        assert any("先梳理读写路径" in (s.get("thinking") or "") for s in nijika_snaps)
        done_parts = [payload for _, kind, payload in evs if kind == "done"][0]["message"]["parts"]
        assert done_parts[0] == {"type": "thinking", "text": "先梳理读写路径与失效窗口\n再比较双删与订阅 binlog 的取舍"}
        tool_part = next(p for p in done_parts if p["type"] == "tool")
        assert tool_part["steps"] == [{"label": "回想以前聊过的", "ok": True}]


@pytest.mark.asyncio(loop_scope="session")
async def test_thread_pagination_and_sidebar_relevant_memories(pool, chat_clean, settings, monkeypatch):
    seal = server.state.sealer
    async with running(settings, monkeypatch, Gateway()) as ac:
        fake = use_fake_brain(monkeypatch)
        tid = await new_thread(ac)
        parent = None
        for i in range(25):
            t = asyncio.create_task(
                ac.post(f"/api/chat/threads/{tid}/messages", json={"parent_id": parent, "text": f"第 {i + 1} 句：聊聊镰仓江之电拍照路线"})
            )
            s = await started(fake, i + 1)
            fake.finish(s["run"], answer=f"第 {i + 1} 答：好呀。")
            done_ev = [p for _, k, p in await read(t) if k == "done"][0]
            parent = done_ev["message"]["id"]

        # 分页窗口：limit 下限为 20（共 50 条消息：25 轮问答）
        p1 = (await ac.get(f"/api/chat/threads/{tid}", params={"limit": "20"})).json()
        assert len(p1["messages"]) == 20 and p1["has_more"] is True and p1["earliest_id"] == p1["messages"][0]["id"]
        p2 = (await ac.get(f"/api/chat/threads/{tid}", params={"limit": "20", "before_id": str(p1["earliest_id"])})).json()
        assert len(p2["messages"]) == 20 and p2["has_more"] is True and p2["messages"][-1]["id"] < p1["earliest_id"]
        p3 = (await ac.get(f"/api/chat/threads/{tid}", params={"limit": "20", "before_id": str(p2["earliest_id"])})).json()
        assert len(p3["messages"]) == 10 and p3["has_more"] is False
        # 不传 limit 时保持全量兼容
        full = (await ac.get(f"/api/chat/threads/{tid}")).json()
        assert len(full["messages"]) == 50 and "has_more" not in full

        # 右侧面板相关记忆：命中已确认画像与日常备忘，排除内部 rule:/lesson: 笔记
        async with pool.acquire() as c:
            await c.execute(
                "INSERT INTO portrait_items(facet, text, quotes, status, seen_at, created_on) VALUES ('want', $1, $2, 'confirmed', current_date, current_date)",
                seal.seal("去镰仓海边拍照喜欢带富士胶片机"),
                seal.seal(json.dumps([{"quote": "去镰仓带富士胶片机", "kind": "talk", "date": "2026-11-23"}], ensure_ascii=False)),
            )
            await c.execute(
                "INSERT INTO butler_notes(key, body, by_user) VALUES ($1, $2, true), ($3, $4, false)",
                "trip:镰仓", seal.seal("镰仓江之电长谷站十点前人最少"),
                "lesson:镰仓内部规则", seal.seal("镰仓内部规则不该出现在侧栏"),
            )
        side = (await ac.get("/api/chat/side", params={"thread": str(tid)})).json()
        mem_texts = [m["text"] for m in side["memories"]]
        assert any("富士胶片机" in x for x in mem_texts)
        assert any("长谷站" in x for x in mem_texts)
        assert not any("内部规则" in x for x in mem_texts)
        # 日常口水话不该靠常见二字词误匹配出无关记忆
        casual_tid = await new_thread(ac)
        ct = asyncio.create_task(ac.post(f"/api/chat/threads/{casual_tid}/messages", json={"parent_id": None, "text": "今天晚上想早点休息"}))
        cs = await started(fake, 26)
        fake.finish(cs["run"], answer="好呀，早点睡。")
        await read(ct)
        assert (await ac.get("/api/chat/side", params={"thread": str(casual_tid)})).json()["memories"] == []


@pytest.mark.asyncio(loop_scope="session")
async def test_user_origin_hand_callback_reports_back_to_origin_thread(pool, chat_clean, settings, monkeypatch):
    async with running(settings, monkeypatch, Gateway()) as ac:
        seal = server.state.sealer
        fake = use_fake_brain(monkeypatch)
        tid = await new_thread(ac)
        async with pool.acquire() as c:
            await c.execute("UPDATE nijika_bridge_state SET host='wsl-test', last_seen_at=now() WHERE id=1")
            origin_run = await c.fetchval(
                "INSERT INTO butler_runs(job, trigger, model, input) VALUES ('ask', 'owner', 'hermes-nijika', $1) RETURNING id",
                seal.seal("帮我把测试服日志清干净，弄完告诉我一声"),
            )
            u_mid = await c.fetchval(
                "INSERT INTO chat_messages(thread_id, role, speaker, parts, status) VALUES ($1, 'user', 'user', $2, 'done') RETURNING id",
                tid, seal.seal(json.dumps([{"type": "text", "text": "帮我把测试服日志清干净，弄完告诉我一声"}], ensure_ascii=False)),
            )
            a_mid = await c.fetchval(
                "INSERT INTO chat_messages(thread_id, parent_id, role, speaker, parts, status, run_id) VALUES ($1, $2, 'assistant', 'nijika', $3, 'done', $4) RETURNING id",
                tid, u_mid, seal.seal(json.dumps([{"type": "text", "text": "好，我派后台去清，办完跟你说。"}], ensure_ascii=False)), origin_run,
            )
            # 中间 needs_review 环节不向用户刷屏
            mid_item_id = await c.fetchval(
                "INSERT INTO butler_items(kind, mode, status, key, title, run_id, exec) VALUES ('派活', 'done', 'done', 'review-step', $1, $2, $3::jsonb) RETURNING id",
                seal.seal("中间代码复查"),
                origin_run,
                json.dumps({"hand": "codex", "state": "needs_review", "auto_dispatched": True}),
            )
            mid_cb_id = await nijika_bridge.on_hand_item_settled(c, seal, mid_item_id, report_excerpt="待复查")
            # 真正办结（state=done）则带 tell 回原会话
            item_id = await c.fetchval(
                "INSERT INTO butler_items(kind, mode, status, key, title, run_id, exec) VALUES ('派活', 'done', 'done', 'clean-logs', $1, $2, $3::jsonb) RETURNING id",
                seal.seal("清理测试服日志"),
                origin_run,
                json.dumps({"hand": "codex", "state": "done", "auto_dispatched": True}),
            )
            # 即使今天已经主动找过多次，本人交代的回音（reply_back）依然畅通无阻
            for i in range(5):
                await growth.log_reach(c, seal, message_id=u_mid, held="", tell_class="thought", sources=[], text=f"随口一提 {i}")
            cb_task_id = await nijika_bridge.on_hand_item_settled(
                c, seal, item_id, report_excerpt="已清理 1.2GB 旧日志并校验服务正常"
            )
        mid_claimed = (await nijika_bridge.poll_and_claim(pool, seal, host="wsl-test", wait_sec=0, lane="bg"))["task"]
        assert mid_claimed["task_id"] == mid_cb_id and mid_claimed["context"]["tell_thread"] == tid
        await nijika_bridge.complete_task(pool, seal, server.state.brain, {"task_id": mid_cb_id, "status": "done", "reply": plain_chat.SILENT_REPLY})
        after_review = (await ac.get(f"/api/chat/threads/{tid}")).json()["messages"]
        assert [m["id"] for m in after_review] == [u_mid, a_mid]

        claimed = (await nijika_bridge.poll_and_claim(pool, seal, host="wsl-test", wait_sec=0, lane="bg"))["task"]
        assert claimed is not None and claimed["task_id"] == cb_task_id
        assert claimed["context"]["user_origin"] is True and claimed["context"]["tell"] is True and claimed["context"]["tell_thread"] == tid

        await nijika_bridge.complete_task(
            pool, seal, server.state.brain,
            {"task_id": cb_task_id, "status": "done", "reply": "刚把测试服那 1.2GB 旧日志清干净了，服务也看了一眼一切正常。"},
        )
        msgs = (await ac.get(f"/api/chat/threads/{tid}")).json()["messages"]
        callback_msg = msgs[-1]
        assert "1.2GB 旧日志清干净了" in callback_msg["parts"][0]["text"]
        # 客户端若还没刷新、仍带着旧的 parent_id=a_mid 发下一句，服务端会自动顺着刚插入的回叫报信往下接，不把报信挤进隐藏旁支
        follow_req = asyncio.create_task(ac.post(f"/api/chat/threads/{tid}/messages", json={"parent_id": a_mid, "text": "太好了，谢谢"}))
        fs = await started(fake, 1)
        fake.finish(fs["run"], answer="不客气！")
        ev_follow = await read(follow_req)
        assert ev_follow[0][2]["user"]["parent_id"] == callback_msg["id"]


@pytest.mark.asyncio(loop_scope="session")
async def test_reply_after_proactive_follow_up_skips_non_chat_run_and_carries_proactive_text(pool, chat_clean, settings, monkeypatch):
    """回归（2026-11-23 线上报错「没叫到虹夏：接着问的那一轮不存在」）：
    「虹夏」主对话里穿插了 follow_up / routine / 无 run_id 的主动消息后，用户直接接着回话或点「重试」时，
    _chain_run 必须跳过非交互后台 run（如 follow_up），续接更早的真实交互 ask 轮，并按助手身份带入中间的主动消息。"""
    monkeypatch.setattr(plain_chat, "NIJIKA_POLL", 0.01)
    async with running(settings, monkeypatch, Gateway()) as ac:
        seal = server.state.sealer
        async with pool.acquire() as c:
            await c.execute("UPDATE nijika_bridge_state SET host='wsl-test', last_seen_at=now() WHERE id=1")
            main_id = await plain_chat.her_thread(c, seal)
            ask_run = await c.fetchval(
                "INSERT INTO butler_runs(job, trigger, model, input, summary, status) VALUES ('ask', 'owner', 'hermes-nijika', $1, $2, 'done') RETURNING id",
                seal.seal("之前聊过的事"),
                seal.seal("好的，我记着。"),
            )
            u1 = await c.fetchval(
                "INSERT INTO chat_messages(thread_id, role, speaker, parts, status) VALUES ($1, 'user', 'user', $2, 'done') RETURNING id",
                main_id, seal.seal(json.dumps([{"type": "text", "text": "之前聊过的事"}], ensure_ascii=False)),
            )
            a1 = await c.fetchval(
                "INSERT INTO chat_messages(thread_id, parent_id, role, speaker, parts, status, run_id) VALUES ($1, $2, 'assistant', 'nijika', $3, 'done', $4) RETURNING id",
                main_id, u1, seal.seal(json.dumps([{"type": "text", "text": "好的，我记着。"}], ensure_ascii=False)), ask_run,
            )
            # 穿插一条后台 follow_up 轮的主动消息（正是导致线上报错「接着问的那一轮不存在」的形态）和一条无 run_id 的主动提醒
            fu_run = await c.fetchval(
                "INSERT INTO butler_runs(job, trigger, model, status) VALUES ('follow_up', 'schedule', 'hermes-nijika', 'done') RETURNING id"
            )
            p1 = await plain_chat.post_from_her(c, seal, text="顺便提一句：明天降温记得加衣服。", thread_id=main_id, run_id=fu_run)
            p2 = await plain_chat.post_from_her(c, seal, text="网盘那档 30TB 付款没扣上，你点开订阅看一眼是哪一档。", thread_id=main_id)
            assert p1 is not None and p2 is not None

        req_task = asyncio.create_task(
            ac.post(f"/api/chat/threads/{main_id}/messages", json={"parent_id": p2["message_id"], "text": "这个我已经解决了，充了点卡进 App Store"})
        )
        claimed = None
        for _ in range(40):
            res = await nijika_bridge.poll_and_claim(pool, seal, host="wsl-test", wait_sec=0, lane="chat")
            claimed = res.get("task") if isinstance(res, dict) else None
            if claimed:
                break
            await asyncio.sleep(0.03)
        assert claimed is not None
        assert claimed["context"]["thread_id"] == ask_run
        assert claimed["context"]["conversation_root"] == ask_run
        delivered = claimed["chat_history"]["delivered"]
        assert [row["platform_message_id"] for row in delivered] == [
            f"hakoniwa-message:{p1['message_id']}", f"hakoniwa-message:{p2['message_id']}",
        ]
        for row, text in zip(delivered, ("明天降温记得加衣服", "网盘那档 30TB 付款没扣上")):
            assert row["role"] == "assistant" and text in row["content"]
            assert text not in claimed["prompt"]

        await nijika_bridge.complete_task(
            pool, seal, server.state.brain,
            {"task_id": claimed["task_id"], "run_id": claimed["run_id"], "status": "done", "reply": "太好啦，那我就把这条账单提醒消掉了！"},
        )
        resp = await asyncio.wait_for(req_task, 5)
        evs = parse(resp.text)
        done_ev = [p for _, k, p in evs if k == "done"][0]
        assert done_ev["message"]["status"] == "done"
        assert "账单提醒消掉了" in done_ev["message"]["parts"][-1]["text"]


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("origin", ["live", "removed", "cancelled"])
async def test_owner_hand_callback_during_next_stream_stays_in_original_thread(pool, chat_clean, settings, monkeypatch, origin):
    """原会话正在答 B 时，A 的回报仍接在该会话、指回 A；失去原链不能转投主对话。"""
    from test_plain_chat import say, turn

    async with running(settings, monkeypatch, Gateway()) as ac:
        seal = server.state.sealer
        fake = use_fake_brain(monkeypatch)
        tid = await new_thread(ac)
        question = "【验收】核对这份样本是否有重复行"
        await turn(ac, fake, tid, question, answer="我在核对。")
        original, ack = (await ac.get(f"/api/chat/threads/{tid}")).json()["messages"]
        run = fake.starts[0]["run"]
        async with pool.acquire() as c:
            main = await plain_chat.her_thread(c, seal)
            assert main != tid
            await c.execute("UPDATE butler_runs SET input=$2, status='done' WHERE id=$1", run, seal.seal(question))
            item = await c.fetchval(
                """INSERT INTO butler_items(kind, mode, status, key, title, run_id, exec)
                   VALUES ('派活', 'done', 'done', 'sample', $1, $2, '{"hand":"sample","state":"done","auto_dispatched":true}') RETURNING id""",
                seal.seal("样本核对"), run)
            cb = await nijika_bridge.on_hand_item_settled(c, seal, item, report_excerpt="样本包含两条重复记录。")
            assert await c.fetchval("SELECT origin_thread_id FROM nijika_inbox WHERE id=$1", cb) == tid
        receipt = {"task_id": cb, "status": "done", "reply": "样本包含两条重复记录。"}
        if origin != "live":
            if origin == "removed":
                await pool.execute("DELETE FROM chat_threads WHERE id=$1", tid)
            else:
                await pool.execute("UPDATE butler_runs SET cancel_requested=true WHERE id=$1", run)
            await nijika_bridge.complete_task(pool, seal, fake, receipt)
            assert not await pool.fetchval("SELECT 1 FROM chat_messages WHERE thread_id=$1 OR id>$2", main, ack["id"])
            return
        pending = say(ac, tid, "【验收】另聊个话题", parent=ack["id"])
        second = await started(fake, 2)
        try:
            assert await pool.fetchval("SELECT status FROM chat_messages WHERE thread_id=$1 ORDER BY id DESC LIMIT 1", tid) == "streaming"
            for _ in range(2):
                async with pool.acquire() as c:
                    note = await nijika_bridge.enqueue_task(
                        c, seal, task_kind="agent_note", sender="event_coalescer", prompt="合成事件",
                        context={"tell": True, "tell_thread": tid, "delivery_key": "event:fixture-01", "push_public": False})
                await nijika_bridge.complete_task(pool, seal, fake, {"task_id": note, "status": "done", "reply": "顺便说一句。"})
            await nijika_bridge.complete_task(pool, seal, fake, receipt)
            assert (await nijika_bridge.complete_task(pool, seal, fake, receipt))["already_complete"]
        finally:
            fake.finish(second["run"], answer="换个话题也好。")
            await read(pending)
        messages = (await ac.get(f"/api/chat/threads/{tid}")).json()["messages"]
        on_main = (await ac.get(f"/api/chat/threads/{main}")).json()["messages"]
        assert [m["parts"][0]["text"] for m in on_main] == ["顺便说一句。"]
        assert len(messages) == 5
        assert [m["parts"][0]["text"] for m in messages[-2:]] == ["换个话题也好。", "样本包含两条重复记录。"]
        assert messages[-1]["parent_id"] == messages[-2]["id"]
        assert any(p.get("type") == "reply_to" and p["message_id"] == original["id"] for p in messages[-1]["parts"])
