"""Wave 3 WSL 虹夏包装层上下文工程不变量确定性回归测试（零死代码，逐条回归异构终审 F1-F13）。"""

from __future__ import annotations

import ast
import asyncio
import contextlib
import contextvars
from dataclasses import dataclass
import importlib.util
import inspect
import json
from pathlib import Path
import subprocess
import sys
import types
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]


def _load_wsl(name: str = "nijika_hermes_daemon_pi_w3") -> tuple:
    spec = importlib.util.spec_from_file_location(name, ROOT / "deploy" / "runtime" / "nijika_hermes_daemon.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod, mod._tb


def test_compact_agent_history_inherits_refs_and_honors_upstream_abort(monkeypatch, tmp_path):
    """手动/启动压缩：依赖上游预提交 abort_on_summary_failure 切替补，不越权做提交后回滚，并正确继承 compacted_portrait_refs。"""
    d, _ = _load_wsl("nijika_daemon_pi_compact")
    pin_var: contextvars.ContextVar = contextvars.ContextVar("pin_pi_compact", default=None)

    @dataclass
    class _Res:
        status: str
        before_messages: list
        after_messages: list
        before_tokens: int
        after_tokens: int

    finalized: list[bool] = []

    def compress_now(agent, history, req, task_id="default"):
        route = pin_var.get()
        model = (route or {}).get("model") or agent.model
        before = list(history)
        if model == "m-abort":
            agent.context_compressor._last_compress_aborted = True
            return _Res("compressed", before, before, 10000, 10000)
        agent.context_compressor._last_compress_aborted = False
        good = {
            "role": "user",
            "content": f"[CONTEXT COMPACTION — REFERENCE ONLY] ok by {model}",
            "_compressed_summary": True,
        }
        return _Res("compressed", before, [good, *before[-2:]], 10000, 2000)

    manual = types.ModuleType("agent.conversation_compression_manual")
    manual.MIN_MESSAGES = 4
    manual.estimate_request_tokens = lambda agent, msgs: 1000 * len(msgs)
    manual.parse_compress_args = lambda raw: raw
    manual.compress_now = compress_now
    conv = types.ModuleType("agent.conversation_compression")
    conv.finalize_context_engine_compression_notification = lambda agent, committed: finalized.append(committed)
    comp = types.ModuleType("agent.context_compressor")

    @contextlib.contextmanager
    def pin_summary_route(route):
        tok = pin_var.set(route)
        try:
            yield
        finally:
            pin_var.reset(tok)

    comp.pin_summary_route = pin_summary_route
    for name, mod in (
        ("agent", types.ModuleType("agent")),
        ("agent.conversation_compression_manual", manual),
        ("agent.conversation_compression", conv),
        ("agent.context_compressor", comp),
    ):
        monkeypatch.setitem(sys.modules, name, mod)

    agent = SimpleNamespace(
        model="m-abort", provider="custom", base_url="https://gw.test/v1", api_key="k",
        api_mode="chat_completions", session_id="s1",
        context_compressor=SimpleNamespace(abort_on_summary_failure=False, _clear_compression_failure_cooldown=lambda: None),
    )
    history = [
        {"role": "user", "content": "旧问题", "display_metadata": {"portrait_refs": ["portrait:17"]}},
        {"role": "assistant", "content": "旧答复"},
        {"role": "user", "content": "中段问题"},
        {"role": "assistant", "content": "中段答复"},
        {"role": "user", "content": "最新问题"},
        {"role": "assistant", "content": "最新答复"},
    ]
    sid, after, info = d.compact_agent_history(
        agent=agent, history=history, current_sid="s1", main_session_file=tmp_path / "main.json",
        summary_models=["m-abort", "m-good"],
        inherited_portrait_refs=["portrait:09"],
    )
    assert sid == "s1" and info["status"] == "compressed" and info["summary_model"] == "m-good"
    assert [t["result"] for t in info["tried"]] == ["summary_failed"]
    assert finalized == [False, True]
    assert info["compacted_portrait_refs_count"] == 2
    assert "compacted_portrait_refs" not in info
    assert after[0]["display_metadata"]["compacted_portrait_refs"] == ["portrait:09", "portrait:17"]


def test_hermes_summary_detection_strict_prefixes_and_compaction_occurred():
    """F2/F4/F11: 仅认 Hermes 原生前缀与合并分隔符，不误判 ## Goal/【会话摘要，也不因非压缩裁剪误报压缩。"""
    _, tb = _load_wsl("nijika_daemon_pi_fmt")
    standalone = {"role": "user", "content": "[CONTEXT COMPACTION — REFERENCE ONLY] Earlier turns were compacted"}
    merged = {
        "role": "user",
        "content": "保留开头\n\n[END OF PRIOR CONTEXT — COMPACTION SUMMARY BELOW]\n\n[CONTEXT COMPACTION — REFERENCE ONLY] 摘要",
    }
    legacy = {"role": "user", "content": "[CONTEXT SUMMARY]: earlier"}
    normal_goal = {"role": "assistant", "content": "## Goal\n先整理任务", "tool_calls": [{"id": "tc1"}]}
    normal_cn = {"role": "user", "content": "【会话摘要】你帮我写个周报模板"}

    assert tb.is_compressed_summary_message(standalone) is True
    assert tb.is_compressed_summary_message(merged) is True
    assert tb.is_compressed_summary_message(legacy) is True
    assert tb.is_compressed_summary_message(normal_goal) is False
    assert tb.is_compressed_summary_message(normal_cn) is False

    # F2: 无 _compressed_summary 元数据且同轮工具调用导致 len(after) >= len(before) 仍能检测压缩
    before = [
        {"role": "user", "content": "旧问题", "display_metadata": {"portrait_refs": ["portrait:17"]}},
        {"role": "assistant", "content": "旧答"},
    ]
    after_with_tools = [
        standalone,
        {"role": "user", "content": "新问"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "t1"}]},
        {"role": "tool", "content": "ok"},
        {"role": "assistant", "content": "新答"},
    ]
    assert tb.compaction_occurred(rotated_sid=False, before_history=before, after_history=after_with_tools) is True
    assert tb.inherit_compacted_portrait_refs(before, after_with_tools) == ["portrait:17"]
    assert after_with_tools[0]["display_metadata"]["compacted_portrait_refs"] == ["portrait:17"]

    # R2-F1: 第二次原地压缩，新旧摘要均以 >200 字符的相同 Hermes 样板开头，且本轮工具调用使 len(after) >= len(before)
    boilerplate = "[CONTEXT COMPACTION — REFERENCE ONLY] " + ("Earlier turns were compacted into the summary below. " * 6)
    before_c2 = [
        {"role": "user", "content": boilerplate + "第一轮核心内容"},
        {"role": "user", "content": "中段问题", "display_metadata": {"portrait_refs": ["portrait:28"]}},
        {"role": "assistant", "content": "中段答复"},
    ]
    after_c2 = [
        {"role": "user", "content": boilerplate + "第二轮核心内容（已折叠中段）"},
        {"role": "user", "content": "新问"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "t2"}]},
        {"role": "tool", "content": "ok"},
        {"role": "assistant", "content": "新答"},
    ]
    assert tb.compaction_occurred(rotated_sid=False, before_history=before_c2, after_history=after_c2) is True
    assert tb.inherit_compacted_portrait_refs(before_c2, after_c2) == ["portrait:28"]

    # F11 + R2-F4: 历史已有摘要时，非压缩裁剪（摘要未变、长度缩短）绝不误报 compaction_occurred
    assert tb.compaction_occurred(rotated_sid=False, before_history=before, after_history=before[:1]) is False
    assert tb.compaction_occurred(rotated_sid=False, before_history=before_c2, after_history=before_c2[:1]) is False


def test_cross_compaction_revocation_hides_internal_keys_and_guards_alignment():
    """F5/F7: 跨深压缩与单轮逐条撤回均不泄露 portrait 内部主键；错位 request 绝不误贴到非摘要行。"""
    _, tb = _load_wsl("nijika_daemon_pi_revoke")
    h0 = [
        {"role": "user", "content": "问题A", "display_metadata": {"run_id": 1, "portrait_refs": ["portrait:17"]}},
        {"role": "assistant", "content": "旧答复A"},
        {"role": "user", "content": "问题B", "display_metadata": {"run_id": 2, "portrait_refs": ["portrait:23"]}},
        {"role": "assistant", "content": "旧答复B"},
        {"role": "user", "content": "问题C(复用17)", "display_metadata": {"run_id": 3, "portrait_refs": ["portrait:17"]}},
        {"role": "assistant", "content": "答复C"},
    ]
    h1 = [{"role": "user", "content": "[CONTEXT COMPACTION — REFERENCE ONLY] 第一轮摘要"}, h0[2], h0[3], h0[4], h0[5]]
    refs1 = tb.inherit_compacted_portrait_refs(h0, h1, inherited=())
    assert refs1 == ["portrait:17"]
    h2 = [{"role": "user", "content": "[CONTEXT COMPACTION — REFERENCE ONLY] 第二轮摘要"}, h0[4], h0[5]]
    refs2 = tb.inherit_compacted_portrait_refs(h1, h2, inherited=refs1)
    assert refs2 == ["portrait:17", "portrait:23"]

    captured: list[list[dict]] = []
    agent = SimpleNamespace(context_compressor=SimpleNamespace(select_context=lambda msgs, **kw: (captured.append(msgs), msgs)[1]))

    # F5: 未压缩单轮撤回同样隐藏内部主键 portrait:17
    inline_u = {"role": "user", "content": "露营带啥？", "display_metadata": {"portrait_refs": ["portrait:17"]}}
    inline_cur = {"role": "user", "content": "现在呢？"}
    with tb.request_context(agent, "", withdrawn_portrait_refs=["portrait:17"]):
        agent.context_compressor.select_context(
            [{"role": "user", "content": "露营带啥？"}, inline_cur],
            conversation_messages=[inline_u, inline_cur],
            incoming_message=inline_cur,
            budget_tokens=64000,
        )
    assert captured[-1][0]["content"] == "露营带啥？"
    assert "已被用户撤回或纠正" in captured[-1][-1]["content"] and "1 项" in captured[-1][-1]["content"]
    assert "portrait:17" not in captured[-1][-1]["content"] and "portrait:17" not in captured[-1][0]["content"]

    # F7: canonical 与 request 中段偏移错位时，只贴真正的摘要行，绝不误贴无关 assistant 行
    wire_summary = {"role": "user", "content": "[CONTEXT COMPACTION — REFERENCE ONLY] 第二轮摘要"}
    asst_row = {"role": "assistant", "content": "普通历史回复"}
    cur_user = {"role": "user", "content": "按最新情况回答"}
    with tb.request_context(
        agent, "",
        withdrawn_portrait_refs=["portrait:17", "portrait:23"],
        compacted_portrait_refs=refs2,
    ):
        agent.context_compressor.select_context(
            [wire_summary, asst_row, cur_user],
            conversation_messages=[{"role": "user", "content": "被删行"}, wire_summary, cur_user],
            incoming_message=cur_user,
            budget_tokens=64000,
        )
    out = captured[-1]
    assert "已被用户撤回或纠正（共 2 项）" in out[0]["content"]
    assert "撤回" not in out[1]["content"]
    assert "portrait:17" not in out[0]["content"] and "【箱庭本轮资料】" not in out[-1]["content"]

    # R2-F2: 同回合内第一次调用时旧轮在原文，第二次调用前发生回合内自动压缩，新摘要立即在同一回合被标作废
    t_old = {"role": "user", "content": "旧行程问题", "display_metadata": {"portrait_refs": ["portrait:77"]}}
    t_cur = {"role": "user", "content": "帮我查完再确认周六行程"}
    with tb.request_context(agent, "", withdrawn_portrait_refs=["portrait:77"], compacted_portrait_refs=()):
        agent.context_compressor.select_context(
            [{"role": "user", "content": "旧行程问题"}, t_cur],
            conversation_messages=[t_old, t_cur],
            incoming_message=t_cur,
            budget_tokens=64000,
        )
        mid_summary = {"role": "user", "content": "[CONTEXT COMPACTION — REFERENCE ONLY] 同回合中途新生成的摘要"}
        agent.context_compressor.select_context(
            [mid_summary, t_cur],
            conversation_messages=[mid_summary, t_cur],
            incoming_message=t_cur,
            budget_tokens=64000,
        )
    assert "已被用户撤回或纠正（共 1 项）" in captured[-1][0]["content"]


class _MemWriter:
    def __init__(self) -> None:
        self.events: list[dict] = []

    def write(self, data: bytes) -> None:
        for ln in data.decode("utf-8").splitlines():
            if ln.strip():
                self.events.append(json.loads(ln))

    async def drain(self) -> None:
        return None


def test_e2e_daemon_epoch_restore_restart_and_non_split_no_overwrite(tmp_path):
    """F3: 手动/自动压缩推高 compaction_epoch 后重启，非 split_input 正常回合结束后落盘的 compacted_portrait_refs 仍完整保留。"""
    d, tb = _load_wsl("nijika_daemon_pi_e2e")
    main_file = tmp_path / "nijika_main_session.json"
    thread_file = tmp_path / "nijika_thread_sessions.json"

    class _FakeAgent:
        def __init__(self, sid: str, *, trigger_compact: bool = True) -> None:
            self.session_id = sid
            self.model = "gpt-6.2-sol"
            self.provider = "custom"
            self.base_url = "https://gw.test/v1"
            self.api_key = "k"
            self.api_mode = "chat_completions"
            self._persist_disabled = False
            self.trigger_compact = trigger_compact
            self.seen_requests: list[list[dict]] = []
            self.context_compressor = SimpleNamespace(select_context=lambda msgs, **kw: msgs)

        def run_conversation(self, user_message, conversation_history=None, task_id=None, **_kw):
            hist = list(conversation_history or [])
            cur = {"role": "user", "content": user_message}
            selected = self.context_compressor.select_context(
                [*hist, cur], conversation_messages=[*hist, cur], incoming_message=cur, budget_tokens=64000
            )
            self.seen_requests.append(selected)
            if self.trigger_compact:
                self.trigger_compact = False
                return {
                    "final_response": "已收到",
                    "messages": [
                        {"role": "user", "content": "[CONTEXT COMPACTION — REFERENCE ONLY] 折叠旧轮"},
                        cur,
                        {"role": "assistant", "content": "已收到"},
                    ],
                }
            return {"final_response": "第二轮回复", "messages": [*hist, cur, {"role": "assistant", "content": "第二轮回复"}]}

    initial_hist = [
        {"role": "user", "content": "第1轮", "display_metadata": {"run_id": 1, "portrait_refs": ["portrait:99"]}},
        {"role": "assistant", "content": "答1"},
        {"role": "user", "content": "第2轮"},
        {"role": "assistant", "content": "答2"},
    ]
    ag1 = _FakeAgent("sid-live", trigger_compact=True)
    d1 = d.NijikaHermesDaemon(
        agent=ag1, session_db=None, initial_session_id="sid-live", initial_history=list(initial_hist),
        main_session_file=main_file, thread_sessions_file=thread_file,
    )
    # 推高 epoch 模拟曾发生手动压缩
    d1._bump_compaction_epoch("sid-live")
    d1._bump_compaction_epoch("sid-live")
    asyncio.run(d1._handle_run_turn(_MemWriter(), {
        "task_id": 101, "run_id": 101, "kind": "user_chat", "prompt": "第3轮触发原地压缩",
        "context": {"standing_notes": [{"key": "pref", "body": "爱喝热可可"}]},
    }))
    assert d1._frozen_prefixes["sid-live"].compacted_portrait_refs == ["portrait:99"]
    assert d1._frozen_prefixes["sid-live"].compaction_epoch == 2

    # 重启新 daemon 实例：基线 _compaction_epochs 不变（仍为 0），fresh 分支显式继承 compacted_portrait_refs 不丢失
    reloaded_hist = [{"role": "user", "content": "[CONTEXT COMPACTION — REFERENCE ONLY] 折叠旧轮"}]
    ag2 = _FakeAgent("sid-live", trigger_compact=False)
    d2 = d.NijikaHermesDaemon(
        agent=ag2, session_db=None, initial_session_id="sid-live", initial_history=reloaded_hist,
        main_session_file=main_file, thread_sessions_file=thread_file,
    )
    assert d2._frozen_prefixes["sid-live"].compacted_portrait_refs == ["portrait:99"]
    asyncio.run(d2._handle_run_turn(_MemWriter(), {
        "task_id": 102, "run_id": 102, "kind": "user_chat", "prompt": "重启后正常非split回合",
        "context": {"withdrawn_portrait_refs": ["portrait:99"], "standing_notes": [{"key": "pref", "body": "爱喝热可可"}]},
    }))
    assert "已被用户撤回或纠正（共 1 项）" in ag2.seen_requests[-1][0]["content"]
    # 关键（R1-F3 + R3-F1 回归）：重启后普通回合保存 candidate_prefix 后，落盘的 compacted_portrait_refs 依然完好
    disk_fp = json.loads((tmp_path / "nijika_frozen_prefixes.json").read_text(encoding="utf-8"))
    assert disk_fp["sid-live"]["compacted_portrait_refs"] == ["portrait:99"]


def test_split_input_tail_observation_dedupe_preserves_diary_and_multipart():
    """尾部热观察去重仅滤除活跃尾部原文已含的 [对话] 行（含 multipart 用户消息），100% 保留日记/跨线程/短句。"""
    _, tb = _load_wsl("nijika_daemon_pi_dedupe")
    history = [
        {"role": "user", "content": "[CONTEXT COMPACTION — REFERENCE ONLY] 摘要里提到另一条线程里聊过的京都旅行计划别忘了"},
        {"role": "user", "content": "昨天那张大阪场贩清单我再核对一下运费"},
        {"role": "assistant", "content": "好呀"},
        {"role": "user", "content": [{"type": "text", "text": "这张截图里的音栖歌词偏移帮我看看"}]},
    ]
    obs = [
        "[12-03 · 对话] 他说「昨天那张大阪场贩清单我再核对一下运费」 → 答「好呀」",
        "[12-03 · 对话] 他说「这张截图里的音栖歌词偏移帮我看看」",
        "[12-03 · 日记] 下午去学校图书馆改论文顺路买了草莓大福",
        "[12-02 · 对话] 他说「另一条线程里聊过的京都旅行计划别忘了」",
        "[12-03 · 对话] 他说「早安呀」",
    ]
    ctx = {"memory_pack": {"observations": obs, "reflections": ["r1"]}}
    out_ctx = tb.dedupe_context_observations(ctx, history)
    kept = out_ctx["memory_pack"]["observations"]
    assert len(kept) == 3
    assert any("日记" in x for x in kept)
    assert any("京都旅行计划" in x for x in kept)
    assert any("早安呀" in x for x in kept)
    assert ctx["memory_pack"]["observations"] == obs


def test_rollback_compatibility_against_real_baseline_e179a39f(tmp_path):
    """F13: 真正加载基线 e179a39f 的 FrozenSessionPrefix.from_dict 解析新版写入的 JSON，零报错、全字段可读。"""
    _, tb_new = _load_wsl("nijika_daemon_pi_rb_new")
    fp = tb_new.FrozenSessionPrefix("sid-rb", 3)
    fp.standing_map = {"k": "v"}
    fp.compacted_portrait_refs = ["portrait:11", "portrait:22"]
    payload = fp.to_dict()
    assert payload["compacted_portrait_refs"] == ["portrait:11", "portrait:22"]
    assert "compacted_portrait_refs" not in tb_new.FrozenSessionPrefix("sid-empty", 0).to_dict()

    # 真正执行基线 e179a39f 版本的 FrozenSessionPrefix.from_dict
    base_src = subprocess.check_output(
        ["git", "-C", str(ROOT), "show", "e179a39f:deploy/wsl/nijika_turn_blocks.py"], text=True
    )
    base_file = tmp_path / "baseline_turn_blocks.py"
    base_file.write_text(base_src, encoding="utf-8")
    spec = importlib.util.spec_from_file_location("baseline_tb_e179a39f", base_file)
    assert spec and spec.loader
    tb_base = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tb_base)

    restored = tb_base.FrozenSessionPrefix.from_dict(json.loads(json.dumps(payload)))
    assert restored is not None
    assert restored.session_id == "sid-rb"
    assert restored.compaction_epoch == 3
    assert restored.standing_map == {"k": "v"}


def test_zero_dead_code_all_new_wsl_helpers_have_live_callers():
    """F12/F13 生死审计守门：AST 核查无死函数、无未调用死参数、无已清理上游依赖函数残留。"""
    tb_path = ROOT / "deploy" / "runtime" / "nijika_turn_blocks.py"
    daemon_path = ROOT / "deploy" / "runtime" / "nijika_hermes_daemon.py"
    tb_tree = ast.parse(tb_path.read_text(encoding="utf-8"))
    daemon_tree = ast.parse(daemon_path.read_text(encoding="utf-8"))

    removed_dead = (
        "estimate_tokens_cjk",
        "estimate_messages_tokens_cjk",
        "find_safe_cut_point",
        "repair_tool_call_atomicity",
        "dedupe_legacy_injected_blocks",
        "validate_compaction_summary_messages",
    )
    defined = {n.name for n in tb_tree.body if isinstance(n, ast.FunctionDef)}
    for dead in removed_dead:
        assert dead not in defined, f"死代码 {dead} 未清理"

    # AST 收集所有 Call 节点的被调用名（含直接调用与 _tb.xxx 属性调用）
    called: set[str] = set()
    for tree in (tb_tree, daemon_tree):
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                if isinstance(node.func, ast.Name):
                    called.add(node.func.id)
                elif isinstance(node.func, ast.Attribute):
                    called.add(node.func.attr)

    live_helpers = (
        "is_compressed_summary_message",
        "compaction_occurred",
        "collect_portrait_refs",
        "inherit_compacted_portrait_refs",
        "dedupe_observations_against_recent_history",
        "dedupe_context_observations",
        "sync_compacted_refs",
    )
    for fn in live_helpers:
        assert fn in defined, f"缺少实效函数 {fn}"
        assert fn in called, f"函数 {fn} 在 AST 中无真实生产调用点"

    # 确认 sync_compacted_refs 不含已删除的死参数 extra_inherited
    _, tb = _load_wsl("nijika_daemon_pi_sig")
    assert "extra_inherited" not in inspect.signature(tb.sync_compacted_refs).parameters
