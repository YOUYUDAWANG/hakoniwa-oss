"""SOTA 第 1 波（2026-11-26）：Talker-Reasoner 快慢双脑解耦 + FERMI 错题原话对齐回归测试。

验证：
1. Talker（chat_agent）剥离重型终端/数据库工具 Schema，只留 hakoniwa_subconscious 与轻量现场动作；
2. hakoniwa_subconscious 在主对话或次对话触发后，后台 Reasoner 办结自动像微信连发第二条短消息追发回原对话线程，且后台车道自身禁套娃；
3. FERMI 错题原话正反例从 chat_message_marks（含父消息原话与 better_reply 重写句）提取、随 user_chat 下发并在同一压缩周期内冻结；
4. standing_notes 不再把 AI 自攒的抽象 rule:* 无上限灌入每轮聊天首包，用户亲笔写的笔记照常保留。
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
WSL_DIR = ROOT / "deploy" / "runtime"
if str(WSL_DIR) not in sys.path:
    sys.path.insert(0, str(WSL_DIR))

import nijika_turn_blocks as turn_blocks  # noqa: E402
from hakoniwa import growth, http_core, nijika_bridge, nijika_inner, nijika_mcp, plain_chat, server  # noqa: E402
from hakoniwa.auth import Principal  # noqa: E402
from test_plain_chat import Gateway, chat_clean, new_thread, running  # noqa: E402, F401


def _daemon_mod():
    spec = importlib.util.spec_from_file_location("nijika_hermes_daemon_w1", WSL_DIR / "nijika_hermes_daemon.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_compaction_refresh_and_talker_toolsets(monkeypatch):
    registry = {}
    def register(name, description, tools):
        registry[name] = set(tools)
    monkeypatch.setitem(sys.modules, "toolsets", SimpleNamespace(create_custom_toolset=register))
    # 默认本人网页主对话归还完整工具集（terminal / browser / nenrin / alife / web）
    full_enabled = ["web", "alife", "terminal", "browser", "nenrin"]
    assert turn_blocks.talker_toolsets(full_enabled) == full_enabled
    # 外部受限入口（restricted=True）仍严格收窄到 TALKER_BASE_TOOLS
    selected, = turn_blocks.talker_toolsets(["web", "alife", "terminal", "nenrin"], restricted=True)
    expected_alife = {
        "mcp__alife__hakoniwa_subconscious",
        "mcp__alife__hakoniwa_nijika_sanctuary", "mcp__alife__hakoniwa_chat_interact",
        "mcp__alife__hakoniwa_nijika_stage", "mcp__alife__hakoniwa_nijika_t3",
        "mcp__alife__hakoniwa_nijika_recall", "mcp__alife__hakoniwa_digest",
        "mcp__alife__hakoniwa_tool_artifact",
        "mcp__alife__hakoniwa_nijika_collab_letter",
        "mcp__alife__hakoniwa_relayed_consent",
    }
    assert registry[selected] == {"web_search", "web_extract"} | expected_alife
    assert "mcp__alife__hakoniwa_add" not in registry[selected]
    assert "mcp__alife__hakoniwa_update" not in registry[selected]
    selected, = turn_blocks.talker_toolsets(["web"], restricted=True)
    assert registry[selected] == {"web_search", "web_extract"}


def test_user_chat_autonomy_rule_guides_selective_batch_artifact_read():
    rule = turn_blocks.USER_CHAT_AUTONOMY_RULE
    assert "hakoniwa_tool_artifact" in rule
    assert "refs" in rule
    assert "不需要的结果不读" in rule
    assert "按实际推理顺序" in rule


def test_format_turn_prompt_strips_internal_plumbing_keys():
    mod = _daemon_mod()
    rendered = mod.format_turn_prompt(
        kind="user_chat",
        job="ask",
        prompt="怎么感觉回复的速度和之前差不多",
        context={
            "_caller_scopes": ["mail", "nijika", "read", "sealed", "write"],
            "chat_model": "gpt-6.2-sol",
            "branch_reset": False,
            "pinned_topic": "虹夏",
            "recent_history_sealed": "enc:v1:dummy",
        },
        session_has_history=True,
    )
    assert "_caller_scopes" not in rendered
    assert "chat_model" not in rendered
    assert "recent_history_sealed" not in rendered
    assert "怎么感觉回复的速度和之前差不多" in rendered


@pytest.mark.asyncio(loop_scope="session")
async def test_bridge_client_flushes_first_visible_delta_immediately_without_batch_wait():
    import tempfile
    spec = importlib.util.spec_from_file_location("nijika_bridge_client_w1", WSL_DIR / "nijika_bridge_client.py")
    assert spec and spec.loader
    bc_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bc_mod)

    with tempfile.TemporaryDirectory(dir="/tmp") as td:
        sock_path = Path(td) / "h.sock"
        first_delta_arrived = asyncio.Event()
        progress_calls: list[tuple[float, dict]] = []

        async def handle_sock(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
            await reader.readline()
            writer.write((json.dumps({"event": "started", "task_id": 1, "session_id": "s1", "model": "gpt-6.2-sol"}) + "\n").encode())
            await writer.drain()
            writer.write((json.dumps({"event": "delta", "task_id": 1, "text": "在呢"}) + "\n").encode())
            await writer.drain()
            await asyncio.wait_for(first_delta_arrived.wait(), timeout=0.4)
            writer.write((json.dumps({"event": "done", "task_id": 1, "status": "done", "reply": "在呢", "session_id": "s1"}) + "\n").encode())
            await writer.drain()
            writer.close()

        srv = await asyncio.start_unix_server(handle_sock, path=str(sock_path))
        try:
            class FakeHTTP:
                async def post_json(self, path: str, payload: dict, *, timeout: float = 15.0):
                    if path == "/api/nijika/bridge/progress":
                        progress_calls.append((asyncio.get_running_loop().time(), dict(payload)))
                        if payload.get("text_delta") == "在呢":
                            first_delta_arrived.set()
                    return {"ok": True}

            client = bc_mod.NijikaBridgeClient(
                http_client=FakeHTTP(),
                sock_path=sock_path,
                delta_batch_sec=5.0,  # 故意设 5s 批推间隔：首字必须零等待立即冲刷，不能卡在定时器里
            )
            t0 = asyncio.get_running_loop().time()
            await client.execute_task({"task_id": 1, "run_id": 10, "kind": "user_chat", "job": "ask", "prompt": "hi", "context": {}})
            delta_times = [ts - t0 for ts, p in progress_calls if p.get("text_delta") == "在呢"]
            assert delta_times and delta_times[0] < 0.25
        finally:
            srv.close()
            await srv.wait_closed()


def test_fermi_block_freezes_within_same_session_epoch():
    mod = _daemon_mod()
    fp = mod.FrozenSessionPrefix("sid-1", 0)
    fermi = {
        "negatives": [{"verdict": "别发这种", "he_said": "好累还没吃饭", "bad_reply": "记得早点休息哦～", "good_reply": "空着肚子哪行，先垫口热乎的！"}],
        "positives": [{"he_said": "看我新调的界面", "good_reply": "留白一拉开整页都透气了！"}],
    }
    p1 = mod.format_turn_prompt(
        kind="user_chat", job="ask", prompt="今晚又忙到现在", context={"fermi_examples": fermi},
        frozen_prefix=fp, session_has_history=False,
    )
    assert "空着肚子哪行" in p1 and "留白一拉开" in p1
    # 同一会话后续轮次且正反例未变：不再重复塞入，保持前缀稳定
    p2 = mod.format_turn_prompt(
        kind="user_chat", job="ask", prompt="去热杯牛奶", context={"fermi_examples": fermi},
        frozen_prefix=fp, session_has_history=True,
    )
    assert "口气对齐真实案例" not in p2


@pytest.mark.asyncio(loop_scope="session")
async def test_subconscious_delegation_posts_followup_into_origin_thread_and_blocks_bg_recursion(
    pool, chat_clean, settings, monkeypatch,
):
    monkeypatch.setattr(plain_chat, "NIJIKA_POLL", 0.01)
    async with running(settings, monkeypatch, Gateway()) as ac:
        sealer = server.state.sealer
        async with pool.acquire() as c:
            await c.execute("UPDATE nijika_bridge_state SET host='wsl-test', last_seen_at=now() WHERE id=1")

        # 开一个次对话并发一句夹带查账需求的话
        side_tid = await new_thread(ac)
        async with pool.acquire() as conn:
            await conn.execute(
                """INSERT INTO music_lyrics_cache(song_id, synced, lines, source, note, checked_at, expires_at, fmt)
                   VALUES ('so-sub-focus', false, $1::jsonb, 'netease', '这一份没有时间轴，不跟唱', now(), now() + interval '3 days', 5)
                   ON CONFLICT (song_id) DO UPDATE SET synced=EXCLUDED.synced, lines=EXCLUDED.lines, note=EXCLUDED.note""",
                [{"t": None, "text": "歌を歌うのは寂しいから"}],
            )
        send_task = asyncio.create_task(
            ac.post(
                f"/api/chat/threads/{side_tid}/messages",
                json={
                    "parent_id": None,
                    "text": "累瘫了，顺便帮我看眼昨天退款到了没",
                    "focus": {"app_label": "听歌", "kind": "song", "title": "シリウスの心臓", "subtitle": "理芽", "id": "so-sub-focus"},
                },
            )
        )
        claimed_chat = None
        for _ in range(40):
            res = await nijika_bridge.poll_and_claim(pool, sealer, host="wsl-test", wait_sec=0, lane="chat")
            claimed_chat = res.get("task") if isinstance(res, dict) else None
            if claimed_chat:
                break
            await asyncio.sleep(0.02)
        assert claimed_chat is not None

        # Talker 在 chat 车道调用 hakoniwa_subconscious 委派后台，然后 1 秒先自然接住第一句
        who = Principal(kind="key", name="nijika", scopes=frozenset({"read", "write", "sealed", "mail", "nijika"}))
        tok = nijika_bridge.set_mcp_turn_meta({
            "task_id": claimed_chat["task_id"],
            "run_id": claimed_chat["run_id"],
            "lane": "chat",
            "session_id": "side-session-42",
        })
        try:
            sub_out = await nijika_mcp.nijika_subconscious_op(
                http_core.state, who, task="核对昨天个人账单与邮箱里的退款是否已到账",
            )
        finally:
            nijika_bridge.reset_mcp_turn_meta(tok)
        assert sub_out["ok"] is True and sub_out["tell_thread"] == side_tid

        await nijika_bridge.complete_task(
            pool, sealer, server.state.brain,
            {"task_id": claimed_chat["task_id"], "run_id": claimed_chat["run_id"], "status": "done", "reply": "先躺会儿喘口气！退款我去翻下账单马上跟你说。"},
        )
        resp = await asyncio.wait_for(send_task, 5)
        assert resp.status_code == 200

        # Reasoner 在 bg 车道认领这条潜意识任务；独立生命周期 run_id=None，避免父 user_chat 结案后 apply_progress 误判取消
        res_bg = await nijika_bridge.poll_and_claim(pool, sealer, host="wsl-test", wait_sec=0, lane="subconscious")
        claimed_bg = res_bg.get("task")
        assert claimed_bg is not None and claimed_bg["job"] == "subconscious"
        assert claimed_bg["run_id"] is None
        assert claimed_bg["context"]["origin_run_id"] == claimed_chat["run_id"]
        assert claimed_bg["context"]["subconscious_session_id"] == "side-session-42"
        assert claimed_bg["context"]["focus_context"]["id"] == "so-sub-focus"
        assert "so-sub-focus" in claimed_bg["prompt"] and "无时间轴（不跟唱）" in claimed_bg["prompt"]

        # 回归：父 user_chat 已 status='done' 后，后台潜意识上报进度绝不能被当成「会话已结束需取消」误杀
        prog = await nijika_bridge.apply_progress(
            pool,
            server.state.brain,
            {
                "task_id": claimed_bg["task_id"],
                "run_id": claimed_bg["run_id"],
                "tool_start": {"name": "hakoniwa_nijika_cinema"},
            },
        )
        assert prog["cancel_requested"] is False

        tok_bg = nijika_bridge.set_mcp_turn_meta({"task_id": claimed_bg["task_id"], "lane": "bg"})
        try:
            blocked = await nijika_mcp.nijika_subconscious_op(http_core.state, who, task="再套娃一次")
            rec_bg = await nijika_mcp.nijika_action_op(
                http_core.state, who, op="suggest", title="核对昨天的退款入账记录", action={"type": "none"}, why="按他刚才在对话里交代的查账记录",
            )
        finally:
            nijika_bridge.reset_mcp_turn_meta(tok_bg)
        assert blocked["ok"] is False and "已经在后台潜意识车道" in blocked["error"]
        assert rec_bg["ok"] is True and rec_bg.get("run_id") == claimed_chat["run_id"]

        # 三车道正式名称 lane="subconscious" 在 Talker 结案后同样必须还原 origin_run_id、设计约定与原对话线程
        tok_sub = nijika_bridge.set_mcp_turn_meta({"task_id": claimed_bg["task_id"], "lane": "subconscious"})
        try:
            async with pool.acquire() as c:
                eff_rid, u_txt, _, _ = await nijika_mcp._resolve_effective_run(c, http_core.state, None)
                sub_tid = await nijika_mcp._chat_thread_of_current_turn(c)
        finally:
            nijika_bridge.reset_mcp_turn_meta(tok_sub)
        assert eff_rid == claimed_chat["run_id"]
        assert "退款到了没" in u_txt
        assert sub_tid == side_tid

        # Reasoner 查完账结案 → 自动在同一条次对话追发第二条短消息，挂上后台新建记录且不覆写父轮摘要
        await nijika_bridge.complete_task(
            pool, sealer, server.state.brain,
            {"task_id": claimed_bg["task_id"], "run_id": claimed_bg["run_id"], "status": "done", "reply": "刚翻完啦，昨天下午退了 3200 日元已经进个人账了！"},
        )
        msgs = (await ac.get(f"/api/chat/threads/{side_tid}")).json()["messages"]
        assistant_msgs = [m for m in msgs if m["role"] == "assistant"]
        assistant_texts = [
            " ".join(p["text"] for p in m["parts"] if p["type"] == "text")
            for m in assistant_msgs
        ]
        assert len(assistant_texts) == 2
        assert "先躺会儿喘口气" in assistant_texts[0]
        assert "3200 日元已经进个人账" in assistant_texts[1]
        second_items = [p for p in assistant_msgs[1]["parts"] if p["type"] == "items"]
        assert second_items and any("退款入账记录" in it.get("title", "") for it in second_items[0]["items"])
        async with pool.acquire() as c:
            parent_summary = sealer.open(await c.fetchval("SELECT summary FROM butler_runs WHERE id = $1", claimed_chat["run_id"]))
        assert "先躺会儿喘口气" in parent_summary and "3200 日元" not in parent_summary

        # 回归：手机 App 发消息且桌面端停留放映厅时，注入一手发送端标识并区分桌面停留画面
        from hakoniwa import presence
        async with pool.acquire() as c:
            await presence.update_presence(c, {"posture": "cinema", "focus_card": {"kind": "cinema", "id": "ep1", "title": "《学生会也有洞！ S01E01》"}})
        ios_send = asyncio.create_task(
            ac.post(
                f"/api/chat/threads/{side_tid}/messages",
                json={"parent_id": assistant_msgs[-1]["id"], "text": "感觉上下滑动还是不够流畅"},
                headers={"User-Agent": "Hakoniwa/0.3 (iPhone; AppleWebKit/605.1.15)"},
            )
        )
        claimed_ios = None
        for _ in range(40):
            res_ios = await nijika_bridge.poll_and_claim(pool, sealer, host="wsl-test", wait_sec=0, lane="chat")
            claimed_ios = res_ios.get("task") if isinstance(res_ios, dict) else None
            if claimed_ios:
                break
            await asyncio.sleep(0.02)
        assert claimed_ios is not None
        assert "【发送端】他这句是从手机上的箱庭 App 发的。" in claimed_ios["prompt"]
        assert "不是他手里的手机界面；除非他明确点名该页，否则别把手机上的问题当成这个页面的问题" in claimed_ios["prompt"]
        mod = _daemon_mod()
        formatted_ios = mod.format_turn_prompt(
            kind="user_chat", job="ask", prompt=claimed_ios["prompt"], context=claimed_ios["context"],
        )
        assert "client_surface" not in formatted_ios
        await nijika_bridge.complete_task(
            pool, sealer, server.state.brain,
            {"task_id": claimed_ios["task_id"], "run_id": claimed_ios["run_id"], "status": "done", "reply": "懂了，是手机 App 里滑动掉帧。"},
        )
        assert (await asyncio.wait_for(ios_send, 5)).status_code == 200


@pytest.mark.asyncio(loop_scope="session")
async def test_fermi_examples_and_standing_notes_drop_abstract_rules(pool, chat_clean, settings, monkeypatch):
    async with running(settings, monkeypatch, Gateway()) as ac:
        sealer = server.state.sealer
        tid = await new_thread(ac)
        async with pool.acquire() as c:
            await c.execute("UPDATE nijika_bridge_state SET host='wsl-test', last_seen_at=now() WHERE id=1")
            # 写入一条用户亲笔笔记、一条偏好笔记、一条 AI 自立抽象 rule:*
            await c.execute(
                "INSERT INTO butler_notes(key, body, by_user) VALUES ($1, $2, true), ($3, $4, false), ($5, $6, false)",
                "user:铁律", sealer.seal("我亲自写的规矩"),
                "pref:口味", sealer.seal("喜欢下北泽波普留白"),
                "rule:别催睡", sealer.seal("抽象检讨书不该再挤占每轮聊天首包"),
            )
            notes = await nijika_mcp.standing_notes(c, sealer)
            note_keys = {n["key"] for n in notes}
            assert "user:铁律" in note_keys and "pref:口味" in note_keys
            assert "rule:别催睡" not in note_keys

            # 构造真实对话对与「别发这种」+ better_reply 重写句
            u1 = await c.fetchval(
                "INSERT INTO chat_messages(thread_id, role, speaker, parts, status) VALUES ($1, 'user', 'user', $2, 'done') RETURNING id",
                tid, plain_chat._seal_parts(sealer, [{"type": "text", "text": "今晚肚子好饿但不想做饭"}]),
            )
            a1 = await c.fetchval(
                "INSERT INTO chat_messages(thread_id, parent_id, role, speaker, parts, status) VALUES ($1, $2, 'assistant', 'nijika', $3, 'done') RETURNING id",
                tid, u1, plain_chat._seal_parts(sealer, [{"type": "text", "text": "建议您合理安排饮食并早点休息哦。"}]),
            )
        await ac.put(f"/api/chat/messages/{a1}/mark", json={"verdict": "dont"})
        ans = await nijika_inner.op(
            http_core.state, op="answer_mark", item_id=a1,
            text="不该端养生客服腔", about="客服说教",
            better_reply="这会儿还做啥饭呀，家里有能直接热一下垫肚子的吗？",
        )
        assert ans["ok"] is True and ans["has_better_reply"] is True

        async with pool.acquire() as c:
            fermi = await growth.fermi_examples(c, sealer, user_text="好饿不想动")
            assert len(fermi["negatives"]) == 1
            neg = fermi["negatives"][0]
            assert "不想做饭" in neg["he_said"]
            assert "建议您合理安排饮食" in neg["bad_reply"]
            assert "家里有能直接热一下" in neg["good_reply"]

            # 认领真实本人 user_chat 任务时自动附带 fermi_examples
            task_id = await nijika_bridge.enqueue_task(
                c, sealer, task_kind="user_chat", prompt="好饿不想动", sender="owner", job="ask", context={"job": "ask"},
            )
        claimed = await nijika_bridge.claim_task(pool, sealer, lane="chat")
        assert claimed is not None and claimed["task_id"] == task_id
        assert claimed["context"]["fermi_examples"]["negatives"][0]["good_reply"].startswith("这会儿还做啥饭呀")


@pytest.mark.asyncio(loop_scope="session")
async def test_nijika_scope_claim_gets_pulse_memory_and_pending_followup_visibility(pool, chat_clean, settings, monkeypatch):
    """回归：1) 线上桥接密钥（write+nijika，无显式 sealed 字样）认领任务时必须拿到 [实时脉搏]/记忆包/偏好笔记/正反例，而外部只读 key 仍被拦截；
    2) 凌晨 0-5 点脉搏自带睡前跨零点日期提示；
    3) 潜意识查办进行中时 GET /api/chat/threads/{id} 返回 pending_followup=True 且 /api/chat/side 展示后台查办；
    4) Emby 季集详情保留外挂字幕语种且每集显式带 subs 列表。"""
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from hakoniwa import cinema

    # 4) 外挂日语字幕识别 + 季集显式 subs 字段
    sp = cinema.media_specs({
        "MediaStreams": [
            {"Type": "Video", "Height": 1080, "Width": 1920, "Codec": "hevc"},
            {"Type": "Subtitle", "Language": "und", "DisplayTitle": "Japanese (SRT External)", "Codec": "subrip", "IsExternal": True},
        ]
    })
    assert sp["subs"] == ["日语"]
    slim = nijika_mcp._slim_emby_detail({
        "id": "s1", "name": "女高中生的虚度日常", "type": "Series",
        "episodes": [
            {"id": "e1", "season": 1, "episode": 1, "name": "第一话", "progress": {"played": False}, "specs": sp},
            {"id": "e2", "season": 1, "episode": 2, "name": "第二话", "progress": {"played": False}, "specs": {"subs": [], "badges": []}},
        ],
    })
    assert slim["episodes"][0]["subs"] == ["日语"]
    assert slim["episodes"][1]["subs"] == []

    async with running(settings, monkeypatch, Gateway()) as ac:
        sealer = server.state.sealer
        tid = await new_thread(ac)
        bridge_out_who = Principal(kind="key", name="nijika-home-out", scopes=frozenset({"write", "nijika"}))
        unpriv_who = Principal(kind="key", name="ro-ext", scopes=frozenset({"read"}))

        async with pool.acquire() as c:
            await c.execute("UPDATE nijika_bridge_state SET host='wsl-test', last_seen_at=now() WHERE id=1")
            await c.execute(
                "INSERT INTO butler_notes(key, body, by_user) VALUES ($1, $2, true)",
                "user:偏好", sealer.seal("深夜直接说重点"),
            )
            # 2) 凌晨 03:30 脉搏带跨零点日期提示，下午 14:00 不带
            late_pulse = await nijika_bridge._build_pulse_header(
                c, sealer, now_dt=datetime(2026, 11, 27, 3, 30, tzinfo=ZoneInfo("Asia/Tokyo")),
            )
            day_pulse = await nijika_bridge._build_pulse_header(
                c, sealer, now_dt=datetime(2026, 11, 27, 14, 0, tzinfo=ZoneInfo("Asia/Tokyo")),
            )
            assert "11-27" in late_pulse and "11-28" in late_pulse and "深夜未睡" in late_pulse
            assert "深夜未睡" not in day_pulse

            # 1) 真实桥接密钥（write+nijika）认领本人对话必须拿到 pulse_header 与 standing_notes
            t_owner = await nijika_bridge.enqueue_task(
                c, sealer, task_kind="user_chat", prompt="现在几点", sender="owner", job="ask", context={"job": "ask"},
            )
            t_ext = await nijika_bridge.enqueue_task(
                c, sealer, task_kind="agent_note", prompt="外部探针", sender="key:ro-ext", job="probe",
                context={"_caller_scopes": ["read"]},
            )

        res_owner = await nijika_bridge.poll_and_claim(pool, sealer, host="wsl-test", wait_sec=0, lane="chat", who=bridge_out_who)
        task_owner = res_owner["task"]
        assert task_owner is not None and task_owner["task_id"] == t_owner
        assert "[实时脉搏]" in task_owner["context"].get("pulse_header", "")
        assert any(n["key"] == "user:偏好" for n in task_owner["context"].get("standing_notes", []))

        res_ext = await nijika_bridge.poll_and_claim(pool, sealer, host="wsl-test", wait_sec=0, lane="bg", who=unpriv_who)
        task_ext = res_ext["task"]
        assert task_ext is not None and task_ext["task_id"] == t_ext
        assert "pulse_header" not in task_ext["context"]
        await nijika_bridge.complete_task(pool, sealer, server.state.brain, {"task_id": t_ext, "status": "done", "reply": ""})

        # 3) 委派潜意识后，会话详情 pending_followup=True 且 side.tasks 可见后台查办；完成后清零并自动落库追发
        tok = nijika_bridge.set_mcp_turn_meta({"task_id": t_owner, "lane": "chat"})
        try:
            async with pool.acquire() as c:
                sub_id = await nijika_bridge.enqueue_task(
                    c, sealer, task_kind="agent_note",
                    prompt="【潜意识后台查办】\n说话层的你已经先接住了他的话；现在由后台潜意识的你调具体工具把下面这件事查清或办妥：\n查 Emby 片库字幕\n\n【回话要求】",
                    sender="subconscious", priority="urgent", run_id=None, job="subconscious",
                    context={"sender": "subconscious", "tell": True, "tell_thread": tid},
                )
        finally:
            nijika_bridge.reset_mcp_turn_meta(tok)

        th_before = (await ac.get(f"/api/chat/threads/{tid}")).json()
        side_before = (await ac.get(f"/api/chat/side?thread={tid}")).json()
        assert th_before["pending_followup"] is True
        assert side_before["her"]["busy"] is True
        assert any(t["kind"] == "subconscious" and t["here"] is True for t in side_before["tasks"])

        claimed_sub = (await nijika_bridge.poll_and_claim(pool, sealer, host="wsl-test", wait_sec=0, lane="subconscious", who=bridge_out_who))["task"]
        assert claimed_sub is not None and claimed_sub["task_id"] == sub_id
        assert "[实时脉搏]" in claimed_sub["context"].get("pulse_header", "")
        await nijika_bridge.complete_task(
            pool, sealer, server.state.brain,
            {"task_id": sub_id, "status": "done", "reply": "查好啦，12 集全有字幕。"},
        )
        th_after = (await ac.get(f"/api/chat/threads/{tid}")).json()
        assert th_after["pending_followup"] is False
        assert any("12 集全有字幕" in str(m["parts"]) for m in th_after["messages"])


@pytest.mark.asyncio(loop_scope="session")
async def test_negative_mark_auto_generates_better_reply_and_injects_into_proactive_tell(
    pool, chat_clean, settings, monkeypatch,
):
    """点下「没懂 / 别发这种」时后台自动写出 FERMI 正例且不被无参 answer_mark 抹掉；主动开口回合（tell=True）同样带正反例。"""
    import httpx
    from test_plain_chat import until

    assert growth._FERMI_REWRITE_ROUTE_VERIFIED is False
    monkeypatch.setattr(growth, "_FERMI_REWRITE_ROUTE_VERIFIED", True)

    rewrite_calls: list[dict] = []

    def rewrite_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "deep-1"}]})
        if request.url.path.endswith("/slots"):
            return httpx.Response(200, json={"data": []})
        body = json.loads(request.content)
        rewrite_calls.append(body)
        out = {
            "better_reply": "（不打扰）——后台排障没落定前不拿内部重试黑话吵他，办妥后再用一句人话汇报结果。",
            "pattern": "工程黑话报信",
        }
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"role": "assistant", "content": json.dumps(out, ensure_ascii=False)}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 80, "completion_tokens": 40},
            },
        )

    gw = Gateway()
    gw.handler = rewrite_handler  # type: ignore[method-assign]
    async with running(settings, monkeypatch, gw, enabled=True) as ac:
        sealer = server.state.sealer
        async with pool.acquire() as c:
            await c.execute("UPDATE nijika_bridge_state SET host='wsl-test', last_seen_at=now() WHERE id=1")
            posted = await plain_chat.post_from_her(
                c, sealer, text="它试了四轮，五十项过了、一项没过，挂在上线超过一个小时。",
            )
            mid = posted["message_id"]

        r = await ac.put(f"/api/chat/messages/{mid}/mark", json={"verdict": "missed"})
        assert r.status_code == 200

        async def _has_better() -> bool:
            async with pool.acquire() as c:
                val = await c.fetchval("SELECT better_reply FROM chat_message_marks WHERE message_id = $1", mid)
                return bool(val)

        for _ in range(50):
            if await _has_better():
                break
            await asyncio.sleep(0.02)
        assert await _has_better()
        assert len(rewrite_calls) == 1

        # 虹夏后续补写 answer_mark 的文字下场但未重传 better_reply 时，不得把自动生成的正例冲空
        ans = await nijika_inner.op(
            http_core.state, op="answer_mark", item_id=mid, text="不该把半截重试过程直接丢给你。",
        )
        assert ans["ok"] is True and ans["has_better_reply"] is True

        # 主动开口找他的后台回合（tell=True）认领并渲染时，也能看到这条「主动开口踩雷」正反例
        bridge_who = Principal(kind="key", name="nijika-home-out", scopes=frozenset({"write", "nijika"}))
        async with pool.acquire() as c:
            p_tid = await nijika_bridge.enqueue_task(
                c, sealer, task_kind="agent_note", prompt="【事件汇总】看看有没有要告诉他的",
                sender="event_coalescer", context={"signal_kind": "coalesced_batch", "tell": True},
            )
        claimed_p = (await nijika_bridge.poll_and_claim(pool, sealer, host="wsl-test", wait_sec=0, lane="bg", who=bridge_who))["task"]
        assert claimed_p is not None and claimed_p["task_id"] == p_tid
        assert "fermi_examples" in claimed_p["context"]
        mod = _daemon_mod()
        rendered_p = mod.format_turn_prompt(
            kind="agent_note", job="", prompt=claimed_p["prompt"], context=claimed_p["context"],
        )
        assert "他标过的说法" in rendered_p and "主动开口找他时踩雷" not in rendered_p
        assert "不拿内部重试黑话吵他" in rendered_p
        await nijika_bridge.complete_task(pool, sealer, server.state.brain, {"task_id": p_tid, "status": "done", "reply": "（不打扰）"})


@pytest.mark.asyncio
async def test_lost_local_steer_receipt_then_append_does_not_reinject_the_first_input():
    daemon = _daemon_mod().NijikaHermesDaemon
    injected = []
    replies = []

    async def write(_writer, obj):
        replies.append(obj)

    me = SimpleNamespace(active_chat_task_id=17, active_side_agents={}, active_bg_task_id=None,
                         active_subconscious_task_id=None, agent=object(), _accepted_steer={},
                         _queue_steer=lambda agent, text: injected.append(text) is None, _write_jsonl=write)
    me._task_agent = lambda req_tid: daemon._task_agent(me, req_tid)

    async def deliver(text, cumulative):
        await daemon._handle_steer(me, None, {"task_id":17, "text":text, "steer_through":cumulative})
        assert replies[-1]["ok"]

    await deliver("同一句", "同一句")
    # 本地 ACK 丢失；用户又逐字相同地说了一次，云端保留两份。
    await deliver("同一句\n同一句", "同一句\n同一句")
    await deliver("同一句\n同一句", "同一句\n同一句")
    assert injected == ["同一句", "同一句"]


@pytest.mark.asyncio
async def test_bridge_completion_recovers_steer_receipt_from_daemon_after_socket_disconnect():
    import tempfile
    from nijika_bridge_client import NijikaBridgeClient

    reached = asyncio.Event()
    received = []
    completed = []

    async def handle(reader, writer):
        msg = json.loads(await reader.readline())
        if msg["cmd"] == "steer":
            received.append(msg)
            reached.set()
            writer.close()  # 该次插话进入了 Hermes，但单条 ACK 未送达。
            return
        writer.write(b'{"event":"started","session_id":"test"}\n')
        await writer.drain()
        await asyncio.wait_for(reached.wait(), 4)
        writer.write(b'{"event":"done","status":"done","accepted_steer":"A","reply":"ok"}\n')
        await writer.drain()
        writer.close()

    class HTTP:
        async def post_json(self, path, payload, **kwargs):
            if path.endswith("/complete"):
                completed.append(payload)
            if path.endswith("/progress") and not received:
                return {"steer_text": "A"}
            return {"ok": True}

    with tempfile.TemporaryDirectory(dir="/tmp") as directory:
        sock = Path(directory) / "s"
        async with await asyncio.start_unix_server(handle, path=str(sock)):
            await NijikaBridgeClient(http_client=HTTP(), sock_path=sock).execute_task(
                {"task_id":17, "run_id":1, "kind":"user_chat", "job":"ask", "prompt":"test", "context":{}})
    assert [(m["task_id"], m["text"], m["steer_through"]) for m in received] == [(17, "A", "A")]
    assert completed[0]["acked_steer"] == "A" and not completed[0].get("unconsumed_steer")


def test_cache_usage_preserves_native_turn_totals_over_two_calls():
    from types import SimpleNamespace
    from hakoniwa.brain.llm import normalize_prompt_usage
    d = _daemon_mod()
    a = SimpleNamespace(session_prompt_tokens=100, session_completion_tokens=20,
                        session_cache_read_tokens=90, session_cache_write_tokens=0, session_api_calls=7)
    before = d._usage_snapshot(a)
    assert d._turn_usage(a, before) == ({}, None)
    a.session_prompt_tokens += 230
    a.session_cache_read_tokens += 190
    a.session_cache_write_tokens += 10
    a.session_completion_tokens += 28
    a.session_api_calls += 2
    usage, count = d._turn_usage(a, before)
    assert (count, usage["tokens_out"]) == (2, 28)
    assert normalize_prompt_usage(usage, usage["tokens_in"]) == (230, 190, 10)


def test_self_report_uses_recorded_timestamp_without_claiming_present_mood():
    from hakoniwa.context_builder import format_memory_pack_block
    for stamp in ("2026-12-02T20:40+09:00", None):
        feel = {"text": "收到玻璃挂坠。", **({"at": stamp} if stamp else {})}
        pack = {"inner": {"feel": feel}}
        for rendered in (format_memory_pack_block(pack), turn_blocks._format_memory_pack_block(pack)):
            assert "收到玻璃挂坠。" in rendered and "这会儿的心情" not in rendered
            assert ("2026-" in rendered) == bool(stamp)
            if stamp:
                assert stamp in rendered
