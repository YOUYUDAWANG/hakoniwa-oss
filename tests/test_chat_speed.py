"""对话提速第一批（2026-11-15）：设置里的对话模型跟着任务到家里；她调工具前说的话等的时候能看到；
对话历史只发一份；账本汇总的分类合计带每类最大的 3 笔。

起因是当天的实测：一句「这个月花销最多的三类」65 秒、19 步，第一个字第 62 秒才出；
设置里选了 Sonnet，她实际跑的是家里环境变量定的挡位和替补。
"""

from __future__ import annotations

import ast
import importlib.util
import json
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

from hakoniwa import domains, nijika_bridge
from hakoniwa.brain.llm import load_config, public_config, save_config
from hakoniwa.seal import Sealer

ROOT = Path(__file__).resolve().parents[1]


def _daemon():
    spec = importlib.util.spec_from_file_location("nijika_hermes_daemon_chat_speed", ROOT / "deploy" / "runtime" / "nijika_hermes_daemon.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_chat_model_from_settings_wins_across_all_turn_kinds():
    mod = _daemon()
    pick = lambda **kw: mod.select_turn_model(fast_model="fast", deep_model="deep", **kw)  # noqa: E731
    # 设置页主对话模型作为唯一真源：用户对话与后台回合统一遵循它
    assert pick(kind="user_chat", job="ask", prompt="早", context={"chat_model": "claude-sonnet-5-5"}) == "claude-sonnet-5-5"
    assert pick(kind="user_chat", job="mentor", prompt="x" * 400, context={"chat_model": "claude-sonnet-5-5", "use_deep": True}) == "claude-sonnet-5-5"
    assert pick(kind="scheduled_job", job="desk", prompt="巡检", context={"chat_model": "claude-sonnet-5-5"}) == "claude-sonnet-5-5"
    assert pick(kind="free_time", job="", prompt="", context={"chat_model": "claude-sonnet-5-5"}) == "claude-sonnet-5-5"
    # 未传或留空时回落 deep_model；显式 depth/effort=fast 时切 fast
    assert pick(kind="user_chat", job="ask", prompt="早", context={}) == "deep"
    assert pick(kind="user_chat", job="ask", prompt="早", context={"chat_model": "  "}) == "deep"
    assert pick(kind="user_chat", job="ask", prompt="早", context={"depth": "fast"}) == "fast"
    assert pick(kind="user_chat", job="ask", prompt="早", context={"effort": "fast"}) == "fast"
    # 替补链不再含已下线/100% 限流的旧 Gemini 项，且覆盖 gpt-6-sol 与任意未知主模型兜底
    mh = mod.ModelHealth(None)
    mh.mark_cooling("gpt-6-sol", "rate_limit")
    assert mh.pick("gpt-6-sol") == "gpt-6.2-sol"
    mh.mark_cooling("custom-new-model", "429")
    assert mh.pick("custom-new-model") == mod.DEFAULT_FALLBACK_MODELS[0]
    for alts in mod.MODEL_FALLBACKS.values():
        assert not any("gemini-4-carbon" in a or "gemini-4-argon" in a for a in alts)


def test_recent_history_only_pads_an_empty_hermes_session():
    mod = _daemon()
    recent = [{"role": "user", "content": "（之前问过）那首歌叫什么"}, {"role": "assistant", "content": "青春コンプレックス"}]
    # session 自己有历史：云端带来的那份不再拼进去（以前同一段话每次模型调用发两遍）
    assert mod.with_history_anchor("再放一遍", recent, session_has_history=True) == "再放一遍"
    # session 是空的（重建后第一次接这段对话）：垫在正文前
    padded = mod.with_history_anchor("再放一遍", recent, session_has_history=False)
    assert "青春コンプレックス" in padded and padded.index("青春コンプレックス") < padded.index("再放一遍")
    assert "【本轮用户消息】" in padded
    assert mod.with_history_anchor("再放一遍", None, session_has_history=False) == "再放一遍"
    assert mod.with_history_anchor("再放一遍", [], session_has_history=False) == "再放一遍"


def test_daemon_agents_do_not_spin_a_thread_per_tool_call():
    # Hermes 在 quiet 模式且有 _print_fn 时每次工具调用起一个转圈线程，停的时候 join 到 0.5 秒
    src = (ROOT / "deploy" / "runtime" / "nijika_hermes_daemon.py").read_text()
    factories = {node.name: node for node in ast.walk(ast.parse(src)) if isinstance(node, ast.FunctionDef)}
    for name in ("make_chat_agent", "make_bg_agent"):
        assert any(
            isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant) and node.value.value is True
            and any(isinstance(target, ast.Attribute) and target.attr == "suppress_status_output" for target in node.targets)
            for node in ast.walk(factories[name])
        ), name


def test_spoken_aside_keeps_her_words_and_drops_drafts():
    assert nijika_bridge.spoken_aside("  我看一下这个月的账。 ") == "我看一下这个月的账。"
    assert nijika_bridge.spoken_aside("") == ""
    # 显式内部思考草稿不显示，但正常英文技术表达不被误杀（W1-6）
    assert nijika_bridge.spoken_aside("thought\nLet's reply clearly and warmly!") == ""
    assert nijika_bridge.spoken_aside("<think>plan tool call</think>") == ""
    assert nijika_bridge.spoken_aside("The user wants the top three categories, we should call the digest tool") == (
        "The user wants the top three categories, we should call the digest tool"
    )
    long = "账" * 900
    shown = nijika_bridge.spoken_aside(long)
    assert len(shown) <= 401 and shown.endswith("…")


@pytest.mark.asyncio(loop_scope="session")
async def test_progress_keeps_what_she_said_before_a_tool_call(pool, clean, settings):
    seal = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        rid = await c.fetchval("INSERT INTO butler_runs(job,trigger,model,status,input) VALUES('ask','owner','bridge','running',$1) RETURNING id", seal.seal("这个月钱花哪了"))
        task_id = await nijika_bridge.enqueue_task(c, seal, task_kind="user_chat", prompt="这个月钱花哪了", run_id=rid)
    brain = SimpleNamespace(live_runs={})
    base = {"task_id": task_id, "run_id": rid}

    # 新客户端：调工具时把她刚说的那句用 say 带来
    await nijika_bridge.apply_progress(pool, brain, base | {"text_delta": "我看一下这个月的账。"})
    assert brain.live_runs[rid]["partial_text"] == "我看一下这个月的账。"
    await nijika_bridge.apply_progress(pool, brain, base | {
        "phase": "tool", "partial_text": "", "say": "我看一下这个月的账。",
        "tool_start": {"id": "c1", "tool": "mcp__alife__hakoniwa_digest", "label": "看汇总"}})
    live = brain.live_runs[rid]
    assert live["said"] == "我看一下这个月的账。"   # 等的时候他看得到
    assert live["partial_text"] == ""                # 但不算进正式回复
    assert live["phase"] == "tool"

    # 同一步里的第二个工具没有新的话：不把上一句冲掉
    await nijika_bridge.apply_progress(pool, brain, base | {"tool_done": {"id": "c1", "tool": "mcp__alife__hakoniwa_digest", "ok": True}})
    await nijika_bridge.apply_progress(pool, brain, base | {
        "phase": "tool", "partial_text": "", "tool_start": {"id": "c2", "tool": "mcp__alife__hakoniwa_list", "label": "查记录"}})
    assert brain.live_runs[rid]["said"] == "我看一下这个月的账。"

    # 旧客户端没有 say：用清空前攒着的那段
    await nijika_bridge.apply_progress(pool, brain, base | {"tool_done": {"id": "c2", "tool": "mcp__alife__hakoniwa_list", "ok": True}})
    await nijika_bridge.apply_progress(pool, brain, base | {"text_delta": "手表那笔退了，我再核一下。"})
    await nijika_bridge.apply_progress(pool, brain, base | {
        "phase": "tool", "partial_text": "", "tool_start": {"id": "c3", "tool": "mcp__alife__hakoniwa_list", "label": "查记录"}})
    assert brain.live_runs[rid]["said"] == "手表那笔退了，我再核一下。"

    # 草稿不进 said
    await nijika_bridge.apply_progress(pool, brain, base | {"phase": "thinking", "partial_text": "", "say": "thought\nLet's reply warmly"})
    assert brain.live_runs[rid]["said"] == "手表那笔退了，我再核一下。"


@pytest.mark.asyncio(loop_scope="session")
async def test_claim_carries_chat_model_and_recent_history_without_plaintext_in_inbox(pool, clean, settings):
    seal = Sealer(settings.seal_key.get_secret_value())
    recent = [{"role": "user", "content": "（之前问过）绝密的上一句"}, {"role": "assistant", "content": "绝密的回答"}]
    async with pool.acquire() as c:
        await nijika_bridge.ensure_state_row(c)
        await c.execute("UPDATE nijika_bridge_state SET host='wsl-nijika', last_seen_at=now() WHERE id=1")
        await save_config(c, seal, {"model_chat": "claude-sonnet-5-5"}, "owner:test")
        tid = await nijika_bridge.enqueue_task(
            c, seal, task_kind="user_chat", prompt="接着说", job="ask",
            context={"job": "ask", "recent_history_sealed": seal.seal(json.dumps(recent, ensure_ascii=False))})
        raw = await c.fetchval("SELECT payload::text FROM nijika_inbox WHERE id=$1", tid)
        assert "绝密" not in raw   # 历史在库里是密封的
    task = await nijika_bridge.claim_task(pool, seal, lane="chat")
    assert task and task["task_id"] == tid
    assert task["context"]["chat_model"] == "claude-sonnet-5-5"
    assert task["context"]["recent_history"] == recent
    assert "recent_history_sealed" not in task["context"]

    # 后台回合也同样带上设置页主对话模型
    async with pool.acquire() as c:
        await c.execute("UPDATE nijika_inbox SET bridge_status='done' WHERE id=$1", tid)
        bg_tid = await nijika_bridge.enqueue_task(c, seal, task_kind="scheduled_job", prompt="巡检", job="desk", context={"job": "desk"})
    bg_task = await nijika_bridge.claim_task(pool, seal, lane="bg")
    assert bg_task and bg_task["task_id"] == bg_tid and bg_task["context"]["chat_model"] == "claude-sonnet-5-5"

    # 主对话模型清空时回落深想模型；两者都清空后不再带
    async with pool.acquire() as c:
        await c.execute("UPDATE nijika_inbox SET bridge_status='done' WHERE id=$1", bg_tid)
        await save_config(c, seal, {"model_chat": "", "model_deep": "gpt-6.2-sol"}, "owner:test")
        tid_fb = await nijika_bridge.enqueue_task(c, seal, task_kind="user_chat", prompt="回落测试", job="ask", context={"job": "ask"})
    task_fb = await nijika_bridge.claim_task(pool, seal, lane="chat", busy_task_id=None)
    assert task_fb and task_fb["task_id"] == tid_fb and task_fb["context"]["chat_model"] == "gpt-6.2-sol"

    async with pool.acquire() as c:
        await c.execute("UPDATE nijika_inbox SET bridge_status='done' WHERE id=$1", tid_fb)
        await save_config(c, seal, {"model_chat": "", "model_deep": ""}, "owner:test")
        tid2 = await nijika_bridge.enqueue_task(c, seal, task_kind="user_chat", prompt="再说一句", job="ask", context={"job": "ask"})
    task2 = await nijika_bridge.claim_task(pool, seal, lane="chat", busy_task_id=None)
    assert task2 and task2["task_id"] == tid2 and "chat_model" not in task2["context"] and "recent_history" not in task2["context"]


@pytest.mark.asyncio(loop_scope="session")
async def test_chat_model_setting_roundtrip(pool, clean, settings):
    seal = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        await save_config(c, seal, {"api_key": "sk-test-1234", "model_deep": "m-deep", "model_chat": " claude-sonnet-5-5 "}, "owner:test")
        cfg = await load_config(c, seal)
    assert cfg.model_chat == "claude-sonnet-5-5"
    pub = public_config(cfg)
    assert pub["model_chat"] == "claude-sonnet-5-5" and "sk-test" not in json.dumps(pub)
    # 设置页有这一项，并且会把它存回去
    page = (ROOT / "hakoniwa" / "static" / "space" / "settings-models.js").read_text()
    assert "name: 'model_chat'" in page and "model_chat: chat.value.trim()" in page and "主对话模型" in page


@pytest.mark.asyncio(loop_scope="session")
async def test_finance_digest_gives_top_items_per_category(pool, clean, settings):
    seal = Sealer(settings.seal_key.get_secret_value())
    day = date(2026, 11, 15)
    async with pool.acquire() as c:
        await c.execute(
            """INSERT INTO transactions(on_date, direction, amount, currency, category, merchant, owner, created_by) VALUES
               ('2026-11-11', '支出', 56000, 'JPY', '数码', 'Apple Watch Ultra 2', '个人', 't'),
               ('2026-11-02', '支出', 1200,  'JPY', '数码', '数据线', '个人', 't'),
               ('2026-11-03', '支出', 300,   'JPY', '数码', '贴膜', '个人', 't'),
               ('2026-11-04', '支出', 90,    'JPY', '数码', '第四笔不进前三', '个人', 't'),
               ('2026-11-05', '支出', 800,   'JPY', '餐饮', '午饭', '个人', 't'),
               ('2026-10-30', '支出', 99999, 'JPY', '数码', '上个月的不算', '个人', 't')""")
        await c.execute(
            "INSERT INTO transactions(on_date, direction, amount, currency, category, merchant, owner, created_by, void_reason) "
            "VALUES ('2026-11-12', '支出', 70000, 'JPY', '数码', '已退货的手表', '个人', 't', '退货')")
        dig = await domains.finance_digest(c, seal, day)
    cats = {x["category"]: x for x in dig["period"]["by_category"]}
    assert cats["数码"]["amount"] == 57590.0
    assert cats["数码"]["top"] == ["11-11 Apple Watch Ultra 2 56000", "11-02 数据线 1200", "11-03 贴膜 300"]
    assert cats["餐饮"]["top"] == ["11-05 午饭 800"]
    assert "已退货的手表" not in json.dumps(dig["period"], ensure_ascii=False)
    assert "上个月的不算" not in json.dumps(dig["period"]["by_category"], ensure_ascii=False)


def test_agent_finance_digest_is_compact_unless_detail_is_asked():
    from hakoniwa.mcp_tools import compact_finance_digest
    full = {
        "period": {"by_category": [{"category": "数码", "currency": "JPY", "amount": 57590.0, "top": ["11-11 Apple Watch Ultra 2 56000"]}]},
        "net_worth": {"JPY": 1.0},
        "accounts": [{"id": 1, "name": "三井住友普通", "kind": "银行", "owner": "个人", "currency": "JPY", "balance": 580000, "note": "长备注" * 50}],
        "recent": [{"id": i, "merchant": "流水" * 40} for i in range(180)],
        "books_detail": {"daigou": {"rows": ["明细" * 500]}},
        "escrow": {"items": [{"id": i, "title": "在途" * 40} for i in range(100)], "count": 100, "gross": {"JPY": 9.0}},
    }
    slim = compact_finance_digest(full)
    assert len(json.dumps(slim, ensure_ascii=False)) < 6000 < len(json.dumps(full, ensure_ascii=False))   # 6000 是她那边只读结果的截短线
    assert slim["period"] == full["period"] and slim["net_worth"] == {"JPY": 1.0}
    assert "recent" not in slim and "books_detail" not in slim
    assert slim["accounts"] == ["三井住友普通（个人·银行）JPY 580000"]
    assert slim["escrow"] == {"count": 100, "gross": {"JPY": 9.0}}
    assert "180 笔流水" in slim["more"] and "100 条在途" in slim["more"] and "detail=true" in slim["more"]
    assert "recent" in full   # 不改原来那份（网页还在用）


def test_digest_tool_tells_her_how_to_write_the_period():
    src = (ROOT / "hakoniwa" / "mcp_tools.py").read_text()
    start = src.index("async def hakoniwa_digest(")
    doc = src[start:src.index("who = await _who_scoped(", start)]
    assert "this_month" in doc and "last_month" in doc and "YYYY-MM" in doc and "detail=true" in doc
    # 写错 period 时把怎么写告诉她，而不是一句「Error executing tool」
    assert "except domains.Invalid as exc" in src[start:src.index("def compact_finance_digest")]


@pytest.mark.asyncio(loop_scope="session")
async def test_owner_chat_keeps_authored_text_apart_from_runtime_material(pool, clean, settings, tmp_path):
    from test_butler import FakeLLM, make_brain

    mod = _daemon()
    brain, _ = await make_brain(pool, settings, FakeLLM([]))
    async with pool.acquire() as conn:
        await nijika_bridge.ensure_state_row(conn)
        await conn.execute("UPDATE nijika_bridge_state SET host='wsl-nijika', last_seen_at=now() WHERE id=1")
    authored = "我自己写的标记\n【主对话】\n还有一行。  "
    try:
        rid, _, _ = await brain._begin_full("ask", "owner", authored, None, context={"main_thread": True})
        task = await nijika_bridge.claim_task(pool, brain.sealer, lane="chat")
        assert task["run_id"] == rid
        assert task["prompt"][:task["user_text_length"]] == authored
    finally:
        await brain.nenrin.aclose()

    class Agent:
        model = "test"
        session_id = "main"
        context_compressor = SimpleNamespace(select_context=lambda *args, **kwargs: None)

        def run_conversation(self, user_message, conversation_history, persist_user_platform_id=None,
                             persist_user_display_metadata=None, **kwargs):
            assert all("瞬态" not in str(row) for row in conversation_history)
            current = {"role": "user", "content": user_message}
            history = [*conversation_history, current]
            request = self.context_compressor.select_context(history, conversation_messages=history,
                                                              incoming_message=current, budget_tokens=0)
            assert request[:-1] == conversation_history
            assert f"瞬态{len(conversation_history)}" in request[-1]["content"]
            assert request[-1]["content"].startswith(user_message)
            assert "瞬态" not in current["content"]
            assert persist_user_platform_id == f"hakoniwa-run:{rid}"
            assert persist_user_display_metadata["run_id"] == rid
            return {"final_response": "好了", "messages": [*conversation_history,
                    {"role": "user", "content": user_message}, {"role": "assistant", "content": "好了"}]}

    class Writer:
        def write(self, line):
            self.last = json.loads(line)
        async def drain(self):
            pass

    agent = Agent()
    daemon = mod.NijikaHermesDaemon(agent=agent, session_db=None, initial_session_id="main",
                                    main_session_file=tmp_path / "main.json")
    writer = Writer()
    for i, text in enumerate((authored, "接着聊")):
        await daemon._handle_run_turn(writer, {**task, "prompt": text + "\n瞬态" + str(2 * i),
                                                "user_text_length": len(text)})
        assert writer.last["status"] == "done"
        assert daemon.history[-2]["content"] == text
        assert agent.context_compressor.select_context([]) is None


def test_request_context_preserves_tool_pairs_and_steering_on_failure():
    mod = _daemon()
    def original(messages, **kwargs):
        return None
    engine = SimpleNamespace(select_context=original)
    agent = SimpleNamespace(context_compressor=engine)
    current = {"role": "user", "content": "本轮", "platform_message_id": "hakoniwa-run:8"}
    history = [{"role": "assistant", "content": "先前答复"}, current,
               {"role": "assistant", "tool_calls": [{"id": "read"}]},
               {"role": "tool", "tool_call_id": "read", "content": "实际结果"},
               {"role": "user", "content": "补充", "display_kind": "steer"}]
    system = {"role": "system", "content": "稳定"}
    with pytest.raises(RuntimeError, match="模拟中止"):
        with mod._tb.request_context(agent, "临时观察"):
            for _ in range(2):
                wire = engine.select_context([system, *history], conversation_messages=history,
                                             incoming_message=dict(current), budget_tokens=1000)
                assert wire[:2] == [system, history[0]]
                assert wire[2]["content"].count("临时观察") == 1
                assert wire[3:] == history[2:]
            raise RuntimeError("模拟中止")
    assert engine.select_context is original
    assert "临时观察" not in str(history)


def test_rewrite_keeps_only_shared_tool_evidence_and_preserves_archive():
    mod = _daemon()
    ancestors = [{"role": "user", "content": "原问题", "platform_message_id": "hakoniwa-run:1"},
                 {"role": "assistant", "content": "查到了", "platform_message_id": "hakoniwa-run:1:reply"}]
    history = [ancestors[0], {"role": "assistant", "tool_calls": [{"id":"tool1"}]},
               {"role": "tool", "tool_call_id": "tool1", "content": "现场数据"},
               {"role": "assistant", "content": "查到了", "_row_id": 13},
               {"role": "user", "content": "被撤回的说法", "platform_message_id": "hakoniwa-run:2"}]
    fork = mod._tb.branch_history(history, ancestors)
    assert [m["role"] for m in fork] == ["user","assistant","tool","assistant"]
    assert "_row_id" not in fork[-1]
    assert history[-2]["_row_id"] == 13 and "被撤回" in str(history[-1])
    assert mod._tb.branch_history(history, []) == []
    assert mod._tb.chat_transcript_text("", {"chat_file_ids":["f1"]}, [{"path":"/tmp/image-1"}], "owner") == (
        "[对话文件 ID: f1]\n[Image attached at: /tmp/image-1]")


@pytest.mark.asyncio(loop_scope="session")
async def test_claim_recovers_real_ancestor_and_delivered_authors(pool, clean, settings):
    from test_butler import FakeLLM, make_brain
    brain, _ = await make_brain(pool, settings, FakeLLM([]))
    try:
        async with pool.acquire() as c:
            await nijika_bridge.ensure_state_row(c)
            await c.execute("UPDATE nijika_bridge_state SET last_seen_at=now() WHERE id=1")
            parent = await c.fetchval("""INSERT INTO butler_runs(job,trigger,model,status,input,summary)
                VALUES ('ask','owner','hermes-nijika','done',$1,$2) RETURNING id""",
                brain.sealer.seal("之前写的话"), brain.sealer.seal("当时的答案"))
        note = {"role": "assistant", "platform_message_id": "hakoniwa-message:900", "content": "已经主动报信"}
        _, _, tid = await brain._begin_full("ask","owner","后来呢",parent, delivered=[note],
                                            context={"delivered":[{"role":"assistant","content":"伪造插入"}]})
        raw = await pool.fetchval("SELECT payload::text FROM nijika_inbox WHERE id=$1", tid)
        assert "已经主动报信" not in raw and "之前写的话" not in raw
        task = await nijika_bridge.claim_task(pool, brain.sealer, lane="chat")
        assert task["chat_history"] == {"delivered": [note], "has_ancestors": True}
        assert [m["content"] for m in task["context"]["recent_history"]] == ["之前写的话","当时的答案"]
    finally:
        await brain.nenrin.aclose()
