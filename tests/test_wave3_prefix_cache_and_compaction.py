"""Wave 3 生产改造验证：prefill_messages 前缀冻结、条目级尾追加纠偏与 In-Cache 状态账本自压缩。"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import importlib.util
import json
import subprocess
import sys
import types
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load_daemon(tag: str = "nhd_wave3_test"):
    path = ROOT / "deploy" / "runtime" / "nijika_hermes_daemon.py"
    spec = importlib.util.spec_from_file_location(tag, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod, mod._tb, mod._tb._sh


class _Writer:
    def __init__(self) -> None:
        self.events: list[dict] = []

    def write(self, raw: bytes) -> None:
        for line in raw.decode("utf-8").splitlines():
            if line.strip():
                self.events.append(json.loads(line))

    async def drain(self) -> None:
        return None

    def close(self) -> None:
        return None

    async def wait_closed(self) -> None:
        return None


def test_prefill_freeze_split_input_stability_restart_and_rebuild(tmp_path):
    """P0-1：split_input 启用 prefill_messages 后跨轮及重启字节恒定、0 落盘历史、中段增量防蒸发、压缩后自动重建。"""
    d, tb, _ = _load_daemon("nhd_w3_prefill")
    main_file = tmp_path / "main_sid.json"
    thread_file = tmp_path / "thread_sids.json"

    class _FakeSplitAgent:
        def __init__(self, sid: str) -> None:
            self.session_id = sid
            self.model = "gpt-6.2-sol"
            self.provider = "custom"
            self.base_url = "https://gw.test/v1"
            self.api_key = "test-key"
            self.api_mode = "chat_completions"
            self.prefill_messages: list[dict] = []
            self._persist_disabled = False
            self.next_compact = False
            self.seen_prefills: list[list[dict]] = []
            self.seen_requests: list[list[dict]] = []
            self.context_compressor = SimpleNamespace(select_context=lambda msgs, **kw: msgs)

        def run_conversation(self, user_message, conversation_history=None, task_id=None, **_kw):
            self.seen_prefills.append(copy.deepcopy(self.prefill_messages))
            cur = {"role": "user", "content": user_message}
            hist = [*list(conversation_history or []), cur]
            req = self.context_compressor.select_context(
                hist, conversation_messages=hist, incoming_message=cur, budget_tokens=64000
            )
            self.seen_requests.append(copy.deepcopy(req))
            if self.next_compact:
                self.next_compact = False
                return {
                    "final_response": "已压缩",
                    "messages": [
                        {"role": "user", "content": "[CONTEXT COMPACTION — REFERENCE ONLY] 摘要", "_compressed_summary": True},
                        cur,
                        {"role": "assistant", "content": "已压缩"},
                    ],
                }
            return {"final_response": "好呀", "messages": [*hist, {"role": "assistant", "content": "好呀"}]}

    notes_v1 = [{"key": "pref:drink", "body": "写论文时喝热焙茶", "by_user": True}]
    fermi_v1 = {"negatives": [{"he_said": "早安", "verdict": "太像客服", "bad_reply": "您好请问有什么可以帮您"}]}
    obs_v1 = ["[12-05 · 日记] 下午把实验脚本跑通了", "[12-05 · 对话] 约定周六下北泽碰头"]
    base_ctx = {
        "pulse_header": "[实时脉搏] 10:00 周六",
        "standing_notes": notes_v1,
        "fermi_examples": fermi_v1,
        "memory_pack": {
            "version": 2,
            "lane": "observational",
            "om_epoch": 1,
            "reflections": ["[长期] 他讨厌客套话"],
            "observations": obs_v1,
            "inner": {"feel": {"text": "今天心里挺稳"}, "views": [{"about": "习惯", "text": "他写代码喜欢先看日志"}]},
        },
    }

    def _make_task(tid: int, text: str, ctx: dict) -> dict:
        return {
            "task_id": tid, "run_id": tid, "kind": "user_chat", "job": "ask",
            "prompt": text, "user_text_length": len(text), "context": copy.deepcopy(ctx),
        }

    ag1 = _FakeSplitAgent("sid-w3-p0")
    d1 = d.NijikaHermesDaemon(agent=ag1, session_db=None, initial_session_id="sid-w3-p0", main_session_file=main_file, thread_sessions_file=thread_file)
    w = _Writer()

    # Turn 1：构建冻结 prefill_messages，history 保持纯净，尾部不复读半静态长块
    asyncio.run(d1._handle_run_turn(w, _make_task(1, "早安", base_ctx)))
    assert len(ag1.seen_prefills[-1]) == 2 and ag1.seen_prefills[-1][0]["role"] == "user"
    pf1 = ag1.seen_prefills[-1][0]["content"]
    assert "喝热焙茶" in pf1 and "太像客服" in pf1 and "先看日志" in pf1 and "实验脚本跑通了" in pf1 and d.USER_CHAT_AUTONOMY_RULE in pf1
    assert "今天心里挺稳" not in pf1  # V5：运行态 feel 不进冻结前缀，改走动态本轮提示以实时更新/清空
    assert ag1.prefill_messages == []  # 离开 request_context 必复原
    tail1 = ag1.seen_requests[-1][-1]["content"]
    assert "[实时脉搏] 10:00 周六" in tail1 and "今天心里挺稳" in tail1
    assert "实验脚本跑通了" not in tail1 and "先看日志" not in tail1 and "太像客服" not in tail1
    assert "喝热焙茶" not in str(d1.history) and "实验脚本跑通了" not in str(d1.history)

    # Turn 2：中段新增 1 条笔记 + 1 条观察 -> prefill_messages 必须逐字节不变，增量进尾部
    ctx_v2 = copy.deepcopy(base_ctx)
    ctx_v2["standing_notes"].append({"key": "pref:snack", "body": "少吃太甜的点心", "by_user": False})
    ctx_v2["memory_pack"]["observations"].append("[12-06 · 对话] 刚刚确认了 StarBoat 参数")
    asyncio.run(d1._handle_run_turn(w, _make_task(2, "帮我看下清单", ctx_v2)))
    assert ag1.seen_prefills[-1][0]["content"] == pf1
    tail2 = ag1.seen_requests[-1][-1]["content"]
    assert "少吃太甜的点心" in tail2 and "StarBoat 参数" in tail2 and "实验脚本跑通了" not in tail2

    # Turn 3：同 payload 再次对话 -> diff_fp 防蒸发生效，中段增量仍随尾部送达且 prefill 依然字节不变
    asyncio.run(d1._handle_run_turn(w, _make_task(3, "接着聊", ctx_v2)))
    assert ag1.seen_prefills[-1][0]["content"] == pf1
    tail3 = ag1.seen_requests[-1][-1]["content"]
    assert "少吃太甜的点心" in tail3 and "StarBoat 参数" in tail3

    # Daemon 重启恢复：prefill_text 与字节快照从磁盘还原，Turn 4 仍逐字节命中冻结前缀
    ag2 = _FakeSplitAgent("sid-w3-p0")
    d2 = d.NijikaHermesDaemon(agent=ag2, session_db=None, initial_session_id="sid-w3-p0", initial_history=copy.deepcopy(d1.history), main_session_file=main_file, thread_sessions_file=thread_file)
    asyncio.run(d2._handle_run_turn(w, _make_task(4, "重启后还在", ctx_v2)))
    assert ag2.seen_prefills[-1][0]["content"] == pf1

    # 发生压缩后 sync_compacted_refs 清空旧 prefill_text；下一轮自动重编包含新笔记/新观察的最新 prefill
    ag2.next_compact = True
    asyncio.run(d2._handle_run_turn(w, _make_task(5, "长对话压缩", ctx_v2)))
    assert d2._frozen_prefixes["sid-w3-p0"].prefill_text == ""
    asyncio.run(d2._handle_run_turn(w, _make_task(6, "压缩后首轮", ctx_v2)))
    pf_rebuilt = ag2.seen_prefills[-1][0]["content"]
    assert "少吃太甜的点心" in pf_rebuilt and "StarBoat 参数" in pf_rebuilt

    # 基线 e179a39f FrozenSessionPrefix.from_dict 向下兼容
    base_src = subprocess.check_output(["git", "-C", str(ROOT), "show", "e179a39f:deploy/wsl/nijika_turn_blocks.py"], text=True)
    tmp_tb = tmp_path / "base_tb.py"
    tmp_tb.write_text(base_src, encoding="utf-8")
    sp = importlib.util.spec_from_file_location("base_tb_compat", tmp_tb)
    tb_old = importlib.util.module_from_spec(sp); sp.loader.exec_module(tb_old)
    restored = tb_old.FrozenSessionPrefix.from_dict(d2._frozen_prefixes["sid-w3-p0"].to_dict())
    assert restored and restored.session_id == "sid-w3-p0"


def test_prefill_freeze_isolation_and_rollback(monkeypatch, tmp_path):
    """隔离与回滚：persona_card / chat_scope / bg 绝不触发 prefill；HAKONIWA_PREFILL_FREEZE=0 退回；ping 上报能力。"""
    d, _, _ = _load_daemon("nhd_w3_iso")
    seen_prefills: list[list[dict]] = []

    class _Ag:
        def __init__(self, sid: str):
            self.session_id, self.model, self.prefill_messages, self._persist_disabled = sid, "gpt-6.2-sol", [], False
            self.context_compressor = SimpleNamespace(select_context=lambda msgs, **kw: msgs)

        def run_conversation(self, user_message, conversation_history=None, **_kw):
            seen_prefills.append(copy.deepcopy(self.prefill_messages))
            return {"final_response": "ok", "messages": [*list(conversation_history or []), {"role": "user", "content": user_message}, {"role": "assistant", "content": "ok"}]}

    ag, bg = _Ag("s-main"), _Ag("s-bg")
    dm = d.NijikaHermesDaemon(agent=ag, bg_agent=bg, session_db=None, initial_session_id="s-main", main_session_file=tmp_path / "m.json", thread_sessions_file=tmp_path / "t.json")
    assert d._tb.prefill_freeze_enabled() is True
    w = _Writer()

    async def _ping():
        r = asyncio.StreamReader()
        r.feed_data(b'{"cmd":"ping"}\n')
        r.feed_eof()
        await dm._handle_client(r, w)

    asyncio.run(_ping())
    assert w.events[-1]["prefill_freeze"] is True
    shared_ctx = {"standing_notes": [{"key": "p", "body": "私人笔记"}], "chat_scope": {"area": "music", "id": "m1"}}
    asyncio.run(dm._handle_run_turn(w, {"task_id": 11, "run_id": 11, "kind": "user_chat", "prompt": "音乐页", "user_text_length": 3, "context": copy.deepcopy(shared_ctx)}))
    asyncio.run(dm._handle_run_turn(w, {"task_id": 12, "run_id": 12, "kind": "scheduled_job", "job": "pm", "prompt": "巡检", "context": {"standing_notes": shared_ctx["standing_notes"]}}))
    assert seen_prefills == [[], []]

    monkeypatch.setenv("HAKONIWA_PREFILL_FREEZE", "0")
    assert d._tb.prefill_freeze_enabled() is False
    asyncio.run(_ping())
    assert w.events[-1]["prefill_freeze"] is False
    asyncio.run(dm._handle_run_turn(w, {"task_id": 13, "run_id": 13, "kind": "user_chat", "prompt": "主聊关开关", "user_text_length": 5, "context": {"standing_notes": shared_ctx["standing_notes"]}}))
    assert seen_prefills[-1] == []


def test_tail_append_withdrawal_preserves_mixed_turn_facts_and_persona_isolation(monkeypatch):
    """P0-2：同轮混合有效决定(zstd level 6)+撤回画像(portrait:103)时零历史改写、不连带误杀、不泄主键；omit_withdrawn_replies=True 仍原地摘除；=0 恢复旧行为。"""
    _, tb, _ = _load_daemon("nhd_w3_tail")
    captured: list[list[dict]] = []
    ag = SimpleNamespace(prefill_messages=[], context_compressor=SimpleNamespace(select_context=lambda m, **kw: (captured.append(copy.deepcopy(m)), m)[1]))
    t5_user = {"role": "user", "content": "StarBoat 快照留 14 天并切到 zstd level 6，顺便看下周末横滨展", "display_metadata": {"run_id": 5, "portrait_refs": ["portrait:103"]}}
    t5_asst = {"role": "assistant", "content": "记下了，StarBoat 快照留 14 天、zstd level 6，周末去看横滨展。"}
    cur = {"role": "user", "content": "汇总下目前方案"}
    hist = [t5_user, t5_asst, cur]
    wire = [{k: v for k, v in m.items() if k != "display_metadata"} for m in hist]

    # 1. 条目级尾追加：T5 原文 0 字节改写（zstd level 6 不被误杀），尾缀不泄 portrait:103 且强调不推翻无关决定
    with tb.request_context(ag, "实时资料", withdrawn_portrait_refs=["portrait:103"], prefill_text="冻结块"):
        assert len(ag.prefill_messages) == 2
        ag.context_compressor.select_context(wire, conversation_messages=hist, incoming_message=cur, budget_tokens=32000)
    assert ag.prefill_messages == []
    assert captured[-1][:2] == wire[:2]
    assert "撤回或纠正" in captured[-1][-1]["content"] and "无关工程与事实决定依然完全有效" in captured[-1][-1]["content"]
    assert "portrait:" not in captured[-1][-1]["content"]

    # 2. digest 路径：普通无 digest 回合 0 次 sha256；有 digest 时仅尾追加不修改旧答复
    old_hash = hashlib.sha256(t5_asst["content"].encode()).hexdigest()
    with tb.request_context(ag, "", withdrawn_answer_digests=[old_hash]):
        ag.context_compressor.select_context(wire, conversation_messages=hist, incoming_message=cur, budget_tokens=32000)
    assert captured[-1][1] == wire[1] and "无关的其他有效工程与事实决定继续保留" in captured[-1][-1]["content"]

    # 3. 共享角色隔离 (omit_withdrawn_replies=True) 仍原地移除关联旧答复
    with tb.request_context(ag, "", withdrawn_portrait_refs=["portrait:103"], omit_withdrawn_replies=True):
        out_persona = ag.context_compressor.select_context(wire, conversation_messages=hist, incoming_message=cur, budget_tokens=32000)
    assert "zstd level 6，周末去看横滨展" not in str(out_persona)

    # 4. HAKONIWA_TAIL_APPEND_WITHDRAWAL=0 一键回滚至原历史行内标注
    monkeypatch.setenv("HAKONIWA_TAIL_APPEND_WITHDRAWAL", "0")
    with tb.request_context(ag, "", withdrawn_portrait_refs=["portrait:103"]):
        ag.context_compressor.select_context(wire, conversation_messages=hist, incoming_message=cur, budget_tokens=32000)
    assert "该资料支撑的旧决定不再有效" in captured[-1][0]["content"]


def test_incache_ledger_self_compaction_and_fallback_guards(monkeypatch):
    """P1：同前缀+同 tools+prompt_cache_key In-Cache 账本压缩、思考链/尾注兼容，及替补/responses/误调工具/禁用/abort 全部安全回退。"""
    d, tb, sh = _load_daemon("nhd_w3_compact")
    llm_calls: list[dict] = []
    fallback_gen_calls: list[list[dict]] = []

    fake_aux = types.ModuleType("agent.auxiliary_client")
    fake_reply = SimpleNamespace(content="<think>冗余思考</think>\n<COMPACTED_STATE_LEDGER>\nACTIVE_TASK: 核对构建\nACTIVE_DECISIONS: 快照14天 zstd level 6\n</COMPACTED_STATE_LEDGER>", tool_calls=None)

    def _fake_call_llm(**kwargs):
        llm_calls.append(copy.deepcopy(kwargs))
        return SimpleNamespace(choices=[SimpleNamespace(message=fake_reply)])

    fake_aux.call_llm = _fake_call_llm
    monkeypatch.setitem(sys.modules, "agent", types.ModuleType("agent"))
    monkeypatch.setitem(sys.modules, "agent.auxiliary_client", fake_aux)

    class _Comp:
        summary_model = ""
        _previous_summary = ""
        _summary_failure_cooldown_until = 0.0
        abort_on_summary_failure = True
        def _compute_summary_budget(self, turns): return 800
        def _strip_summary_prefix(self, s): return s.replace("[CONTEXT COMPACTION — REFERENCE ONLY]\n", "")
        def _with_summary_prefix(self, s): return f"[CONTEXT COMPACTION — REFERENCE ONLY]\n{s}"
        def _generate_summary(self, msgs, focus_topic=None):
            fallback_gen_calls.append(msgs)
            return "[CONTEXT COMPACTION — REFERENCE ONLY]\nfallback summary"
        def compress(self, msgs):
            s = self._generate_summary(msgs[:-1])
            return [{"role": "user", "content": s, "_compressed_summary": True}, msgs[-1]]

    sample_tool = {"type": "function", "function": {"name": "hakoniwa_digest", "parameters": {"type": "object"}}}
    ag = SimpleNamespace(
        session_id="sid-cache", model="gpt-6.2-sol", provider="custom",
        base_url="https://gw.test/v1", api_key="k", api_mode="chat_completions",
        _cached_system_prompt="SYS_PROMPT", ephemeral_system_prompt="",
        prefill_messages=[], tools=[sample_tool], context_compressor=_Comp(),
    )
    sh.install_summary_hygiene_hook(ag)
    turns = [
        {"role": "user", "content": "查一下状态 <!-- hakoniwa_prov:b64:e30 -->", "display_metadata": {"portrait_refs": ["portrait:12"]}},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "hakoniwa_digest", "arguments": '{"b":2,"a":1}'}}]},
        {"role": "tool", "tool_call_id": "c1", "content": "ok"},
        {"role": "assistant", "content": "状态正常"},
        {"role": "user", "content": "最新问题"},
    ]

    # 1. 成功走 In-Cache：同 system + 同 prefill_messages + 已规范化 wire_turns + tools + prompt_cache_key；剥离 <think>；保留 hakoniwa_prov
    with tb.request_context(ag, "", withdrawn_portrait_refs=["portrait:99"], prefill_text="PF_BLOCK"):
        out_msgs = ag.context_compressor.compress(turns)
    assert len(llm_calls) == 1
    req_msgs = llm_calls[0]["messages"]
    assert req_msgs[0] == {"role": "system", "content": "SYS_PROMPT"}
    assert req_msgs[1]["content"] == "PF_BLOCK" and req_msgs[2]["content"] == tb._PREFILL_ACK
    assert req_msgs[3]["content"] == "查一下状态"
    assert req_msgs[4]["tool_calls"][0]["function"]["arguments"] == '{"a":1,"b":2}'
    assert llm_calls[0]["tools"] == [sample_tool]
    assert llm_calls[0]["extra_body"] == {}
    assert "<COMPACTED_STATE_LEDGER>" in out_msgs[0]["content"] and "<think>" not in out_msgs[0]["content"]
    assert "hakoniwa_prov:" in out_msgs[0]["content"] and fallback_gen_calls == []

    # 2. 五类安全回退：替补模型 / responses / 误调工具 / HAKONIWA_INCACHE_COMPACT=0 / call_llm 抛错均回退原生 gen_fn
    with sh.bind_summary_target_model("grok-4.7"):
        ag.context_compressor._generate_summary(turns[:-1])
    ag.api_mode = "responses"
    ag.context_compressor._generate_summary(turns[:-1])
    ag.api_mode = "chat_completions"
    fake_reply.tool_calls = [{"id": "bad"}]
    ag.context_compressor._generate_summary(turns[:-1])
    fake_reply.tool_calls = None
    monkeypatch.setenv("HAKONIWA_INCACHE_COMPACT", "0")
    ag.context_compressor._generate_summary(turns[:-1])
    monkeypatch.delenv("HAKONIWA_INCACHE_COMPACT", raising=False)
    fake_aux.call_llm = lambda **_kw: (_ for _ in ()).throw(RuntimeError("boom"))
    ag.context_compressor._generate_summary(turns[:-1])
    assert len(llm_calls) == 2 and len(fallback_gen_calls) == 5


def test_w3_b1_ledger_partial_scrub_and_omit_only_fallback(monkeypatch):
    """W3-B1：撤回会话唯一 portrait 时绝不全删 <COMPACTED_STATE_LEDGER>；omit_withdrawn_replies=True 时回退原生脱敏摘要；尾附源映射。"""
    _, tb, sh = _load_daemon("nhd_w3_b1")
    ledger = (
        "[CONTEXT COMPACTION — REFERENCE ONLY]\n"
        "<COMPACTED_STATE_LEDGER>\n"
        "ACTIVE_TASK: 核对构建\n"
        "ACTIVE_DECISIONS: 数据库端口固定 55488；周末去横滨看展 [ref=portrait:17]\n"
        "FACTS_AND_CONSTRAINTS: 喜欢喝加冰可乐 [ref=portrait:17]\n"
        "</COMPACTED_STATE_LEDGER>"
    )
    entries = [{"refs": ["portrait:17"], "user_terms": ["横滨看展", "加冰可乐"], "answer_terms": []}]
    scrubbed, info = sh.scrub_summary_withdrawn_provenance(
        ledger, inherited_refs=["portrait:17"], inherited_entries=entries,
        withdrawn_refs={"portrait:17"}, valid_refs=set(), omit_only=False, append_notice=True,
    )
    assert info["legacy_untracked"] is False and "<COMPACTED_STATE_LEDGER>" in scrubbed and "</COMPACTED_STATE_LEDGER>" in scrubbed
    assert "ACTIVE_DECISIONS: 数据库端口固定 55488" in scrubbed
    assert "横滨看展" not in scrubbed and "加冰可乐" not in scrubbed
    assert "FACTS_AND_CONSTRAINTS: None" in scrubbed

    llm_calls: list[dict] = []
    gen_calls: list[list[dict]] = []
    fake_aux = types.ModuleType("agent.auxiliary_client")
    fake_aux.call_llm = lambda **kw: (llm_calls.append(kw), SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="X" * 60, tool_calls=None))]))[1]
    monkeypatch.setitem(sys.modules, "agent", types.ModuleType("agent"))
    monkeypatch.setitem(sys.modules, "agent.auxiliary_client", fake_aux)
    ag = SimpleNamespace(
        model="gpt-6.2-sol", base_url="https://gw.test/v1", api_key="k", api_mode="chat_completions",
        _cached_system_prompt="SYS", prefill_messages=[], tools=[],
        context_compressor=SimpleNamespace(
            _previous_summary="", _summary_failure_cooldown_until=0.0,
            _generate_summary=lambda m: (gen_calls.append(m), "[CONTEXT COMPACTION — REFERENCE ONLY]\nfallback")[1],
        ),
    )
    sh.install_summary_hygiene_hook(ag)
    turns = [{"role": "user", "content": "周末安排", "display_metadata": {"portrait_refs": ["portrait:17"]}}, {"role": "assistant", "content": "ok"}]
    with tb.request_context(ag, "", withdrawn_portrait_refs=["portrait:17"], omit_withdrawn_replies=True):
        ag.context_compressor._generate_summary(turns)
    assert llm_calls == [] and len(gen_calls) == 1

    built = sh.build_incache_ledger_messages(ag, turns)
    assert built is not None and "[ref=portrait:17]" not in str(built[:-1]) and "[ref=portrait:17]" in built[-1]["content"]


def test_w3_b2_unpruned_prefix_strict_whitelist_and_cache_key_parity(monkeypatch):
    """W3-B2：从 before_snap 取未裁剪完整前缀、严格白名单剥离持久化键、优先 api_content、对齐 _build_api_kwargs 缓存键与 _iteration_summary_api_messages。"""
    _, tb, sh = _load_daemon("nhd_w3_b2")
    llm_calls: list[dict] = []
    fake_aux = types.ModuleType("agent.auxiliary_client")
    fake_aux.call_llm = lambda **kw: (llm_calls.append(copy.deepcopy(kw)), SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="<COMPACTED_STATE_LEDGER>\nACTIVE_TASK: None\nFACTS_AND_CONSTRAINTS: keep 14d\n</COMPACTED_STATE_LEDGER>", tool_calls=None))]))[1]
    monkeypatch.setitem(sys.modules, "agent", types.ModuleType("agent"))
    monkeypatch.setitem(sys.modules, "agent.auxiliary_client", fake_aux)

    class _Cmp:
        _previous_summary = ""
        _summary_failure_cooldown_until = 0.0
        def _compute_summary_budget(self, turns): return 600
        def _with_summary_prefix(self, s): return f"[CONTEXT COMPACTION — REFERENCE ONLY]\n{s}"
        def _generate_summary(self, msgs, focus_topic=None): return "orig"
        def compress(self, msgs):
            # 模拟上游 protect_first_n=1 切片 + _prune_old_tool_results 改写旧工具回执
            pruned_slice = [copy.deepcopy(msgs[1]), {**copy.deepcopy(msgs[2]), "content": "[Old tool output cleared]"}]
            return [{"role": "user", "content": self._generate_summary(pruned_slice), "_compressed_summary": True}, msgs[-1]]

    ag = SimpleNamespace(
        session_id="s-b2", model="gpt-6.2-sol", base_url="https://gw.test/v1", api_key="k", api_mode="chat_completions",
        _cached_system_prompt="SYS", prefill_messages=[], tools=[],
        _build_api_kwargs=lambda _m: {"prompt_cache_key": "hash-abc"},
        context_compressor=_Cmp(),
    )
    sh.install_summary_hygiene_hook(ag)
    full_hist = [
        {"role": "user", "content": "开场白", "api_content": "开场白\n[API正文]", "message_uid": "u0", "timestamp": 1, "display_kind": "chat"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "t1", "type": "function", "function": {"name": "read", "arguments": '{"b":2,"a":1}'}}], "codex_reasoning_items": [1]},
        {"role": "tool", "tool_call_id": "t1", "name": "read", "tool_name": "read", "data_use": "x", "content": "真实完整工具回执"},
        {"role": "user", "content": "尾轮保留"},
    ]
    ag.context_compressor.compress(full_hist)
    req = llm_calls[-1]["messages"]
    assert llm_calls[-1]["extra_body"] == {"prompt_cache_key": "hash-abc"}
    assert req[1]["content"] == "开场白\n[API正文]" and req[3]["content"] == "真实完整工具回执"
    for k in ("timestamp", "message_uid", "display_kind", "tool_name", "data_use", "codex_reasoning_items"):
        assert k not in str(req[:-1])
    assert "name" not in req[3]  # tool role 不带 name

    # 优先复用 _iteration_summary_api_messages（若有）
    fake_helpers = types.ModuleType("agent.chat_completion_helpers")
    fake_helpers._iteration_summary_api_messages = lambda _ag, _src: [{"role": "system", "content": "NATIVE_SYS"}, {"role": "user", "content": "NATIVE_TURN <!-- hakoniwa_prov:b64:e30 -->"}]
    monkeypatch.setitem(sys.modules, "agent.chat_completion_helpers", fake_helpers)
    with tb.bind_prefill_messages(ag, "PF_TEXT"):
        msgs_native = sh.build_incache_ledger_messages(ag, full_hist[:2])
    assert msgs_native[0] == {"role": "system", "content": "NATIVE_SYS"}
    assert msgs_native[1]["content"] == "PF_TEXT" and msgs_native[3]["content"] == "NATIVE_TURN"


def test_w3_i1_prepared_compaction_copy_isolation_and_handle_compact_prefill(monkeypatch, tmp_path):
    """W3-I1：PreparedCompaction 拷贝压缩器并发隔离不串写原 _previous_summary；_handle_compact 同步挂载 prefill_messages。"""
    import contextvars as _cv
    d, tb, sh = _load_daemon("nhd_w3_i1")
    seen_models_and_pf: list[tuple[str, list[dict]]] = []

    class _RealComp:
        summary_model = ""
        _previous_summary = "ORIG_PREV"
        _summary_failure_cooldown_until = 0.0
        abort_on_summary_failure = True
        def _compute_summary_budget(self, _t): return 600
        def _with_summary_prefix(self, s): return f"[CONTEXT COMPACTION — REFERENCE ONLY]\n{s}"
        def _generate_summary(self, msgs, focus_topic=None):
            self._previous_summary = "FALLBACK_PREV"
            return "[CONTEXT COMPACTION — REFERENCE ONLY]\nfallback"

    fake_aux = types.ModuleType("agent.auxiliary_client")
    fake_aux.call_llm = lambda **kw: (
        seen_models_and_pf.append((kw["model"], copy.deepcopy(kw["messages"]))),
        SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="<COMPACTED_STATE_LEDGER>\nACTIVE_TASK: None\nACTIVE_DECISIONS: new\n</COMPACTED_STATE_LEDGER>", tool_calls=None))]),
    )[1]
    monkeypatch.setitem(sys.modules, "agent", types.ModuleType("agent"))
    monkeypatch.setitem(sys.modules, "agent.auxiliary_client", fake_aux)

    ag = SimpleNamespace(
        session_id="s-i1", model="gpt-6.2-sol", base_url="https://gw.test/v1", api_key="k", api_mode="chat_completions",
        _cached_system_prompt="SYS", prefill_messages=[], tools=[], context_compressor=_RealComp(),
    )
    sh.install_summary_hygiene_hook(ag)

    # 1. 在 request_context 内复制 context，退出后由 worker = copy.copy(compressor) 在后台运行：绝不覆盖 ORIG_PREV 且继承 prefill_messages
    with tb.request_context(ag, "", prefill_text="BG_PF_BLOCK"):
        bg_ctx = _cv.copy_context()
    assert ag.prefill_messages == []

    def _run_bg_worker():
        worker = copy.copy(ag.context_compressor)
        worker._generate_summary([{"role": "user", "content": "后台预压轮"}, {"role": "assistant", "content": "好"}])
        return worker._previous_summary

    worker_prev = bg_ctx.run(_run_bg_worker)
    assert ag.context_compressor._previous_summary == "ORIG_PREV"
    assert "ACTIVE_DECISIONS: new" in worker_prev
    assert any(m["content"] == "BG_PF_BLOCK" for m in seen_models_and_pf[-1][1])

    # 2. _handle_compact 回合外压缩同步从 frozen_prefixes 挂载 prefill_text 并复原 agent.prefill_messages
    manual = types.ModuleType("agent.conversation_compression_manual")
    manual.MIN_MESSAGES = 2
    manual.estimate_request_tokens = lambda _a, m: 1000 * len(m)
    manual.parse_compress_args = lambda raw: raw
    seen_manual_pf: list[list[dict]] = []
    manual.compress_now = lambda agent, hist, req, task_id="default": (
        seen_manual_pf.append(copy.deepcopy(agent.prefill_messages)),
        SimpleNamespace(status="compressed", before_messages=hist, after_messages=[{"role": "user", "content": "[CONTEXT COMPACTION — REFERENCE ONLY] done", "_compressed_summary": True}, *hist[-1:]], before_tokens=2000, after_tokens=500),
    )[1]
    conv = types.ModuleType("agent.conversation_compression")
    conv.finalize_context_engine_compression_notification = lambda *_a: None
    comp = types.ModuleType("agent.context_compressor")
    comp.pin_summary_route = lambda _r: tb.contextlib.nullcontext()
    monkeypatch.setitem(sys.modules, "agent.conversation_compression_manual", manual)
    monkeypatch.setitem(sys.modules, "agent.conversation_compression", conv)
    monkeypatch.setitem(sys.modules, "agent.context_compressor", comp)

    ag.context_compressor.select_context = lambda m, **_kw: m
    dm = d.NijikaHermesDaemon(agent=ag, session_db=None, initial_session_id="s-i1", initial_history=[{"role": "user", "content": "1"}, {"role": "assistant", "content": "2"}], main_session_file=tmp_path / "m.json", thread_sessions_file=tmp_path / "t.json")
    fp = tb.FrozenSessionPrefix("s-i1", 0); fp.prefill_text = "MANUAL_COMPACT_PF"
    dm._frozen_prefixes["s-i1"] = fp
    w = _Writer()
    asyncio.run(dm._handle_compact(w, {"keep_last": 2}))
    assert seen_manual_pf[-1] and seen_manual_pf[-1][0]["content"] == "MANUAL_COMPACT_PF"
    assert ag.prefill_messages == []


def test_prefill_invalidation_on_permission_privacy_withdrawal_and_goal_changes(monkeypatch, tmp_path):
    """闭环第3/8条：隐私边界、权限变化、笔记删改/关键目标新增、epoch/缩减观察、撤回联动及回滚开关下零扩权。"""
    d, tb, _ = _load_daemon("nhd_w3_inv")
    seen_prefills: list[list[dict]] = []

    class _Ag:
        def __init__(self, sid: str) -> None:
            self.session_id, self.model, self.prefill_messages, self._persist_disabled = sid, "gpt-6.2-sol", [], False
            self.context_compressor = SimpleNamespace(select_context=lambda m, **_kw: m)

        def run_conversation(self, user_message, conversation_history=None, **_kw):
            seen_prefills.append(copy.deepcopy(self.prefill_messages))
            return {"final_response": "ok", "messages": [*list(conversation_history or []), {"role": "user", "content": user_message}, {"role": "assistant", "content": "ok"}]}

    ag = _Ag("s-inv")
    dm = d.NijikaHermesDaemon(agent=ag, session_db=None, initial_session_id="s-inv", main_session_file=tmp_path / "m.json", thread_sessions_file=tmp_path / "t.json")
    w = _Writer()

    base_ctx = {
        "standing_notes": [{"key": "pref:drink", "body": "写论文时喝热焙茶", "by_user": True}],
        "fermi_examples": {"positives": [{"he_said": "在吗", "good_reply": "我在呀"}]},
        "memory_pack": {
            "version": 2,
            "lane": "observational",
            "om_epoch": 1,
            "reflections": ["[长期] 先给结论"],
            "observations": ["[12-05 · 日记] 旧观察一", "[12-05 · 对话] 旧观察二"],
        },
        "goal_continuity": {"goal_id": 10, "step": "phase-1"},
        "wake": {"source": "user", "hidden": False, "allow_silence": False, "trusted_input": True},
    }

    def _run(tid: int, prompt: str, ctx: dict, *, user_source: str = "owner") -> None:
        task = {
            "task_id": tid, "run_id": tid, "kind": "user_chat", "job": "ask",
            "prompt": prompt, "user_text_length": len(prompt), "user_source": user_source, "context": copy.deepcopy(ctx),
        }
        asyncio.run(dm._handle_run_turn(w, task))

    # 1. 首轮建立冻结前缀
    _run(1, "首轮", base_ctx)
    assert len(seen_prefills[-1]) == 2
    pf1 = seen_prefills[-1][0]["content"]
    assert "喝热焙茶" in pf1 and "旧观察一" in pf1

    # 2. 受限/不可信/非本人回合：绝不复用私域冻结前缀，且不污染主聊 _frozen_prefixes
    restricted_cases = [
        ({**base_ctx, "scope": "work"}, "owner"),
        ({**base_ctx, "sensitive": True}, "owner"),
        ({**base_ctx, "no_observe": True}, "owner"),
        ({**base_ctx, "agent_chat": True}, "owner"),
        ({**base_ctx, "wake": {"source": "inbound", "hidden": False, "allow_silence": False, "trusted_input": False}}, "owner"),
        (base_ctx, "external"),
    ]
    saved_fp_text = dm._frozen_prefixes["s-inv"].prefill_text
    for idx, (r_ctx, r_src) in enumerate(restricted_cases, start=2):
        _run(idx, f"受限{idx}", r_ctx, user_source=r_src)
        assert seen_prefills[-1] == []
        assert tb.prepare_split_prefill({**r_ctx, "user_source": r_src}, frozen=dm._frozen_prefixes["s-inv"].clone())[0] == ""
        assert dm._frozen_prefixes["s-inv"].prefill_text == saved_fp_text

    # 3. 追加普通 pref:* 与同 epoch 追加观察，并随之触发无关 portrait 撤回 -> 冻结前缀必须逐字节不变保缓存
    ctx_append = copy.deepcopy(base_ctx)
    ctx_append["standing_notes"].append({"key": "pref:snack", "body": "晚间加餐吃苏打饼干", "by_user": False})
    ctx_append["memory_pack"]["observations"].append("[12-06 · 对话] 刚追加的新观察三")
    _run(20, "正常增量", ctx_append)
    assert seen_prefills[-1][0]["content"] == pf1
    ctx_withdrawn_unrelated = copy.deepcopy(ctx_append)
    ctx_withdrawn_unrelated["withdrawn_portrait_refs"] = ["portrait:103"]
    _run(21, "撤回无关画像", ctx_withdrawn_unrelated)
    assert seen_prefills[-1][0]["content"] == pf1

    # 4. 撤回导致冻结块内资料改变（如删除或修改已冻结 note）-> 立即失效重建，旧内容物理消失
    ctx_withdrawn_note = copy.deepcopy(ctx_withdrawn_unrelated)
    ctx_withdrawn_note["standing_notes"] = [{"key": "pref:snack", "body": "晚间加餐吃苏打饼干", "by_user": False}]
    ctx_withdrawn_note["withdrawn_portrait_refs"] = ["portrait:103", "portrait:204"]
    _run(22, "撤回已冻结笔记", ctx_withdrawn_note)
    pf_after_withdraw = seen_prefills[-1][0]["content"]
    assert pf_after_withdraw != pf1 and "喝热焙茶" not in pf_after_withdraw and "苏打饼干" in pf_after_withdraw

    # 5. 新增关键目标/权限隐私键、om_epoch 递增、观察缩减/改写均触发失效重建
    ctx_goal_note = copy.deepcopy(ctx_withdrawn_note)
    ctx_goal_note["standing_notes"].append({"key": "goal:q4", "body": "先稳住跨机恢复再做减法", "by_user": True})
    _run(23, "新增关键目标笔记", ctx_goal_note)
    pf_goal = seen_prefills[-1][0]["content"]
    assert pf_goal != pf_after_withdraw and "先稳住跨机恢复再做减法" in pf_goal

    ctx_epoch = copy.deepcopy(ctx_goal_note)
    ctx_epoch["memory_pack"]["om_epoch"] = 2
    ctx_epoch["memory_pack"]["observations"] = ["[12-06 · 日记] epoch2 重编观察"]
    _run(24, "epoch递增", ctx_epoch)
    pf_epoch2 = seen_prefills[-1][0]["content"]
    assert pf_epoch2 != pf_goal and "旧观察一" not in pf_epoch2 and "epoch2 重编观察" in pf_epoch2

    ctx_shrink = copy.deepcopy(ctx_epoch)
    ctx_shrink["memory_pack"]["observations"] = []
    ctx_shrink["memory_pack"]["reflections"] = []
    _run(25, "观察被清空缩减", ctx_shrink)
    assert seen_prefills[-1][0]["content"] != pf_epoch2 and "epoch2 重编观察" not in seen_prefills[-1][0]["content"]

    # 6. goal_continuity 或 wake 元数据变更使旧 prefill_sig 失效并刷新冻结状态，次轮继续保持恒定
    _run(26, "恢复epoch2基线", ctx_epoch)
    ctx_goal_obj = copy.deepcopy(ctx_epoch)
    ctx_goal_obj["memory_pack"]["observations"].append("[12-06 · 对话] 准备收尾观察")
    _run(27, "稳态观察增量", ctx_goal_obj)
    pf_before_goal_update = seen_prefills[-1][0]["content"]
    assert "准备收尾观察" not in pf_before_goal_update
    ctx_goal_obj2 = copy.deepcopy(ctx_goal_obj)
    ctx_goal_obj2["goal_continuity"] = {"goal_id": 10, "step": "phase-2"}
    ctx_goal_obj2["wake"] = {"source": "subconscious", "hidden": False, "allow_silence": False, "trusted_input": True}
    sig_before = dict(dm._frozen_prefixes["s-inv"].prefill_sig)
    _run(28, "重要目标与wake变更", ctx_goal_obj2)
    sig_after = dict(dm._frozen_prefixes["s-inv"].prefill_sig)
    assert sig_after["goal"] != sig_before["goal"] and sig_after["perm"] != sig_before["perm"]
    pf_after_goal_update = seen_prefills[-1][0]["content"]
    assert "准备收尾观察" in pf_after_goal_update and pf_after_goal_update != pf_before_goal_update
    _run(29, "新目标稳态复访", ctx_goal_obj2)
    assert seen_prefills[-1][0]["content"] == pf_after_goal_update

    # 7. 回滚开关全部关闭时，隐私受限隔离与 omit_withdrawn_replies=True 依然不降级
    monkeypatch.setenv("HAKONIWA_PREFILL_FREEZE", "0")
    monkeypatch.setenv("HAKONIWA_TAIL_APPEND_WITHDRAWAL", "0")
    monkeypatch.setenv("HAKONIWA_INCACHE_COMPACT", "0")
    _run(30, "关开关+受限", {**base_ctx, "sensitive": True})
    assert seen_prefills[-1] == []
    captured_req: list[list[dict]] = []
    ag.context_compressor = SimpleNamespace(select_context=lambda m, **_kw: (captured_req.append(copy.deepcopy(m)), m)[1])
    hist = [
        {"role": "user", "content": "秘事", "display_metadata": {"portrait_refs": ["portrait:77"]}},
        {"role": "assistant", "content": "机密旧答复"},
        {"role": "user", "content": "继续"},
    ]
    wire = [{k: v for k, v in m.items() if k != "display_metadata"} for m in hist]
    with tb.request_context(ag, "", withdrawn_portrait_refs=["portrait:77"], omit_withdrawn_replies=True):
        out_omit = ag.context_compressor.select_context(wire, conversation_messages=hist, incoming_message=hist[-1], budget_tokens=32000)
    assert "机密旧答复" not in str(out_omit)
